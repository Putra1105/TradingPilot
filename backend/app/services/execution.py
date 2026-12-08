"""Place the entry order for an accepted signal. Idempotent and resumable.

Flow: the PENDING order is committed before the exchange is called, so a crash after the
call can be resumed with the same client_order_id instead of placing a second order.
"""

import logging
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Order, Signal
from app.domain.enums import OrderStatus, OrderType, Side, SignalStatus
from app.domain.risk import RiskLimits, RiskViolation, build_trade_plan
from app.domain.signals import ParsedSignal
from app.exchange.base import (
    ExchangeAdapter,
    ExchangeError,
    ExchangeUnavailable,
    OrderRequest,
    OrderResult,
)
from app.exchange.factory import LiveTradingForbidden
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


def _create_pending_order(
    session: Session, signal: Signal, adapter: ExchangeAdapter, limits: RiskLimits, balance: Decimal
) -> Order | None:
    if signal.status != SignalStatus.ACCEPTED:
        raise SignalNotExecutable(f"signal {signal.id} is {signal.status}, not ACCEPTED")

    try:
        plan = build_trade_plan(_parsed_from_signal(signal), limits, balance)
    except RiskViolation as exc:
        transition(session, signal, SignalStatus.FAILED, {"code": exc.code, "detail": exc.detail})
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
            "balance": str(balance),
        },
    )
    session.add(order)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return _load_order(session, signal.tenant_id, signal.id)
    return order


def _apply_result(session: Session, signal: Signal, order: Order, result: OrderResult) -> None:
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
    transition(session, signal, SignalStatus.EXECUTED, {"order_id": str(order.id)})


def execute_signal(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    signal_id: uuid.UUID,
    adapter: ExchangeAdapter,
    limits: RiskLimits,
    balance: Decimal,
) -> Order | None:
    """Return the signal's order, placing it if needed. Commits its own transactions."""
    if adapter.is_live:
        raise LiveTradingForbidden("live exchange adapters are not allowed")

    signal = _load_signal(session, tenant_id, signal_id)
    order = _load_order(session, tenant_id, signal_id)
    if order is None:
        order = _create_pending_order(session, signal, adapter, limits, balance)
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

    _apply_result(session, signal, order, result)
    session.commit()
    return order
