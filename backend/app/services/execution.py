"""Place the entry order for an accepted signal. Idempotent and resumable.

Flow: the PENDING order is committed before the exchange is called, so a crash after the
call can be resumed with the same client_order_id instead of placing a second order.
"""

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Order, Position, Signal, TenantSettings
from app.domain.enums import OrderStatus, OrderType, PositionStatus, Side, SignalStatus
from app.domain.risk import RiskViolation, build_trade_plan
from app.domain.signals import ParsedSignal
from app.exchange.base import (
    ExchangeAdapter,
    ExchangeError,
    ExchangeUnavailable,
    OrderRequest,
    OrderResult,
)
from app.exchange.factory import LiveTradingForbidden
from app.services.account import TradingContext
from app.services.events import transition

logger = logging.getLogger(__name__)


class SignalNotFound(LookupError):
    pass


class SignalNotExecutable(RuntimeError):
    pass


def client_order_id_for(signal_id: uuid.UUID) -> str:
    # Binance allows up to 36 chars of [.A-Z:/a-z0-9_-]; deterministic per signal.
    return f"tp-{signal_id.hex}"


def _parsed_from_signal(signal: Signal) -> ParsedSignal:
    if (
        signal.symbol is None
        or signal.side is None
        or signal.entry_low is None
        or signal.entry_high is None
        or signal.stop_loss is None
        or not signal.take_profits
    ):
        raise SignalNotExecutable(f"signal {signal.id} has incomplete parsed fields")
    return ParsedSignal(
        symbol=signal.symbol,
        side=Side(signal.side),
        entry_low=signal.entry_low,
        entry_high=signal.entry_high,
        stop_loss=signal.stop_loss,
        take_profits=tuple(Decimal(tp) for tp in signal.take_profits),
        leverage=signal.leverage,
        stop_loss_is_default=bool(signal.stop_loss_is_default),
    )


def _request_from_order(order: Order) -> OrderRequest:
    return OrderRequest(
        client_order_id=order.client_order_id,
        symbol=order.symbol,
        side=Side(order.side),
        order_type=OrderType(order.order_type),
        quantity=order.quantity,
        price=order.price,
        leverage=order.leverage,
        stop_loss=order.stop_loss,
        take_profits=tuple(Decimal(tp) for tp in order.take_profits),
    )


def _load_signal(session: Session, tenant_id: uuid.UUID, signal_id: uuid.UUID) -> Signal:
    signal = session.scalar(
        select(Signal)
        .where(Signal.id == signal_id, Signal.tenant_id == tenant_id)
        .with_for_update()
    )
    if signal is None:
        raise SignalNotFound(f"signal {signal_id} not found for tenant {tenant_id}")
    return signal


def _load_order(session: Session, tenant_id: uuid.UUID, signal_id: uuid.UUID) -> Order | None:
    return session.scalar(
        select(Order).where(Order.tenant_id == tenant_id, Order.signal_id == signal_id)
    )


def _as_utc(value: datetime) -> datetime:
    # PostgreSQL returns aware datetimes; SQLite (tests) drops the zone but stores UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _create_pending_order(
    session: Session,
    signal: Signal,
    adapter: ExchangeAdapter,
    context: TradingContext,
    now: datetime,
) -> Order | None:
    if signal.status != SignalStatus.ACCEPTED:
        raise SignalNotExecutable(f"signal {signal.id} is {signal.status}, not ACCEPTED")

    age = now - _as_utc(signal.received_at)
    if age > context.max_signal_age:
        detail = f"signal is {int(age.total_seconds())}s old at execution"
        transition(session, signal, SignalStatus.FAILED, {"code": "STALE_SIGNAL", "detail": detail})
        session.commit()
        return None

    parsed = _parsed_from_signal(signal)
    try:
        plan = build_trade_plan(
            parsed,
            context.limits,
            context.balance,
            context.available_margin,
            # The worst price the entry can fill at, so the risk never exceeds the plan.
            entry_price=parsed.near_entry if adapter.enters_at_zone_edge else None,
        )
    except RiskViolation as exc:
        transition(session, signal, SignalStatus.FAILED, {"code": exc.code, "detail": exc.detail})
        session.commit()
        return None

    if adapter.is_live and (problem := live_guard_problem(context, plan.margin)):
        code, detail = problem
        transition(session, signal, SignalStatus.FAILED, {"code": code, "detail": detail})
        session.commit()
        return None

    order = Order(
        id=uuid.uuid4(),
        tenant_id=signal.tenant_id,
        signal_id=signal.id,
        client_order_id=client_order_id_for(signal.id),
        exchange=adapter.name,
        is_paper=not adapter.is_live,
        symbol=plan.symbol,
        side=plan.side,
        order_type=OrderType.LIMIT,
        quantity=plan.quantity,
        price=plan.entry_price,
        leverage=plan.leverage,
        stop_loss=plan.stop_loss,
        take_profits=[str(tp) for tp in plan.take_profits],
        filled_quantity=Decimal(0),
    )
    transition(
        session,
        order,
        OrderStatus.PENDING,
        {
            "quantity": str(plan.quantity),
            "notional": str(plan.notional),
            "margin": str(plan.margin),
            "risk_amount": str(plan.risk_amount),
            "balance": str(context.balance),
            "available_margin": None
            if context.available_margin is None
            else str(context.available_margin),
            "risk_limits_enforced": context.limits.enforce,
            "sizing": context.limits.sizing_mode,
            "stop_loss_is_default": bool(signal.stop_loss_is_default),
        },
    )
    session.add(order)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return _load_order(session, signal.tenant_id, signal.id)
    return order


def live_guard_problem(context: TradingContext, margin: Decimal) -> tuple[str, str] | None:
    """Why a real-money entry must not be placed, or None. See ADR 0008."""
    guard = context.live_guard
    if context.mode != "REAL" or guard is None:
        return ("LIVE_NOT_READY", "REAL mode guards are missing")
    if margin > guard.max_margin_usdt:
        return (
            "LIVE_MARGIN_CAP",
            f"margin {margin.quantize(Decimal('0.01'))} USDT above the cap of "
            f"{guard.max_margin_usdt} USDT",
        )
    if guard.realized_today <= -guard.daily_loss_limit_usdt:
        return (
            "DAILY_LOSS_LIMIT",
            f"realized today {guard.realized_today.quantize(Decimal('0.01'))} USDT reached the "
            f"daily loss limit of {guard.daily_loss_limit_usdt} USDT",
        )
    if guard.open_positions >= guard.max_open_positions:
        return (
            "MAX_OPEN_POSITIONS",
            f"{guard.open_positions} real positions open, the limit is {guard.max_open_positions}",
        )
    return None


def _step_stop_after_tp(session: Session, tenant_id: uuid.UUID) -> bool:
    row = session.get(TenantSettings, tenant_id)
    return bool(row and row.step_stop_after_tp)


def _open_position(session: Session, order: Order, now: datetime) -> Position:
    position = Position(
        id=uuid.uuid4(),
        tenant_id=order.tenant_id,
        signal_id=order.signal_id,
        order_id=order.id,
        symbol=order.symbol,
        side=order.side,
        entry_price=order.avg_fill_price,
        quantity=order.filled_quantity,
        remaining_quantity=order.filled_quantity,
        leverage=order.leverage,
        stop_loss=order.stop_loss,
        initial_stop_loss=order.stop_loss,
        step_stop_after_tp=_step_stop_after_tp(session, order.tenant_id),
        is_live=not order.is_paper,
        take_profits=list(order.take_profits),
        take_profits_hit=0,
        realized_pnl=Decimal(0),
        opened_at=now,
    )
    transition(
        session,
        position,
        PositionStatus.OPEN,
        {"entry_price": str(position.entry_price), "quantity": str(position.quantity)},
    )
    session.add(position)
    return position


def _apply_result(
    session: Session, signal: Signal, order: Order, result: OrderResult, now: datetime
) -> None:
    order.exchange_order_id = result.exchange_order_id
    detail = {"exchange_order_id": result.exchange_order_id, **result.raw}

    if result.status == OrderStatus.REJECTED:
        transition(session, order, OrderStatus.REJECTED, detail)
        transition(session, signal, SignalStatus.FAILED, {"order_id": str(order.id), **detail})
        return

    transition(session, order, OrderStatus.SUBMITTED, detail)
    if result.status in (OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED):
        order.filled_quantity = result.filled_quantity
        order.avg_fill_price = result.avg_fill_price
        transition(
            session,
            order,
            result.status,
            {
                "filled_quantity": str(result.filled_quantity),
                "avg_fill_price": str(result.avg_fill_price),
            },
        )
    if result.status == OrderStatus.FILLED:
        _open_position(session, order, now)
    transition(session, signal, SignalStatus.EXECUTED, {"order_id": str(order.id)})


def fail_signal(
    session: Session, tenant_id: uuid.UUID, signal_id: uuid.UUID, code: str, detail: str
) -> None:
    """Mark an ACCEPTED signal FAILED without an order (e.g. REAL mode is not ready)."""
    signal = _load_signal(session, tenant_id, signal_id)
    no_order = _load_order(session, tenant_id, signal_id) is None
    if signal.status == SignalStatus.ACCEPTED and no_order:
        transition(session, signal, SignalStatus.FAILED, {"code": code, "detail": detail[:500]})
    session.commit()


def execute_signal(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    signal_id: uuid.UUID,
    adapter: ExchangeAdapter,
    context: TradingContext,
    now: datetime | None = None,
) -> Order | None:
    """Return the signal's order, placing it if needed. Commits its own transactions.

    A new order is never opened for a signal older than max_signal_age. An order that is
    already PENDING is still resumed, because it may already exist on the exchange.
    """
    if adapter.is_live and (context.mode != "REAL" or context.live_guard is None):
        # Only the REAL-mode resolver (services/trading_mode.py) builds a live adapter and a
        # context with its guards; anything else is a bug and must not reach the exchange.
        raise LiveTradingForbidden("real-money execution needs a REAL-mode context")

    now = now or datetime.now(UTC)
    signal = _load_signal(session, tenant_id, signal_id)
    order = _load_order(session, tenant_id, signal_id)
    if order is None:
        order = _create_pending_order(session, signal, adapter, context, now)
        if order is None:
            return None
        signal = _load_signal(session, tenant_id, signal_id)

    if order.status != OrderStatus.PENDING:
        return order

    try:
        result = adapter.place_order(_request_from_order(order))
    except ExchangeUnavailable:
        logger.warning("exchange outcome unknown for order %s; left PENDING", order.id)
        raise
    except ExchangeError as exc:
        transition(session, order, OrderStatus.FAILED, {"error": str(exc)[:500]})
        transition(session, signal, SignalStatus.FAILED, {"order_id": str(order.id)})
        session.commit()
        return order

    _apply_result(session, signal, order, result, now)
    session.commit()
    return order
