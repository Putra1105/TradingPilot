"""Keep exchange orders and positions (TESTNET and REAL) in step with Binance.

Run every monitor pass, per (tenant, exchange) that has working orders or open positions:
- reconcile_entries: entry orders still working on the exchange (SUBMITTED / partly
  filled). A fill opens the position; an entry not filled within the timeout is cancelled.
- sync_positions: for every open testnet position, make sure its stop loss and take-profit
  orders exist (placing any that are missing, so a failed placement is retried), and turn
  the ones Binance executed into position fills at the real price and quantity.

- stepped stop: with the rule on, every take profit that fills replaces the stop order by one
  a level higher (entry, TP1, TP2, ...). Each level has its own client id, so the move is
  idempotent too. If the price is already back past the new stop, the rest is closed at
  market, which is what that stop would have done.
- emergency_close: cancel working entries and protective orders and close what is left of
  every exchange position with a reduce-only MARKET order (the dashboard's emergency stop).

Every step is idempotent: orders have deterministic client ids and are looked up before
they are placed, so a crash or a repeated pass never places a second order.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Order, Position
from app.domain.enums import OrderStatus, PositionStatus, Side
from app.domain.positions import CloseReason, Fill, pnl, stepped_stop, stop_close_reason
from app.exchange.base import ExchangeError
from app.exchange.binance_testnet import (
    BinanceRequestError,
    BinanceTestnetAdapter,
    plan_take_profits,
    stepped_stop_id,
    take_profit_id,
)
from app.services.events import transition
from app.services.execution import _open_position
from app.services.positions import apply_fill, move_stop, stop_note

logger = logging.getLogger(__name__)

# Binance: the trigger price is already passed, so the conditional order is refused.
WOULD_TRIGGER_NOW = -2021

_WORKING = (OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# ---- entries ----------------------------------------------------------------------


def reconcile_entries(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    entry_timeout: timedelta,
    now: datetime | None = None,
    tenant_id: uuid.UUID | None = None,
) -> int:
    """Update working entry orders from the exchange. Returns how many changed.

    tenant_id limits the pass to one tenant (REAL: each tenant has its own key)."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        stmt = select(Order.id).where(Order.exchange == adapter.name, Order.status.in_(_WORKING))
        if tenant_id is not None:
            stmt = stmt.where(Order.tenant_id == tenant_id)
        ids = session.scalars(stmt).all()
    changed = 0
    for order_id in ids:
        try:
            changed += _reconcile_one(session_factory, adapter, order_id, entry_timeout, now)
        except ExchangeError:
            logger.exception("reconcile failed for order %s; retrying next pass", order_id)
    return changed


def _reconcile_one(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    order_id: uuid.UUID,
    entry_timeout: timedelta,
    now: datetime,
) -> int:
    with session_factory() as session:
        order = session.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None or order.status not in _WORKING:
            return 0
        result = adapter.get_order(order.client_order_id, order.symbol)
        if result is None:
            logger.warning("order %s not found on the exchange", order.client_order_id)
            return 0

        timed_out = now - _as_utc(order.created_at) > entry_timeout
        if timed_out and result.status in _WORKING:
            adapter.cancel_order(order.client_order_id, order.symbol)
            result = adapter.get_order(order.client_order_id, order.symbol) or result

        before = (order.status, order.filled_quantity)
        if result.filled_quantity > order.filled_quantity:
            order.filled_quantity = result.filled_quantity
            order.avg_fill_price = result.avg_fill_price
        detail = {
            "filled_quantity": str(result.filled_quantity),
            "avg_fill_price": str(result.avg_fill_price),
            "timed_out": timed_out,
        }
        if result.status == OrderStatus.FILLED:
            transition(session, order, OrderStatus.FILLED, detail)
        elif result.status == OrderStatus.PARTIALLY_FILLED:
            if result.filled_quantity != before[1]:
                transition(session, order, OrderStatus.PARTIALLY_FILLED, detail)
        elif result.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED):
            target = OrderStatus.CANCELLED
            if order.status == OrderStatus.SUBMITTED and result.status == OrderStatus.REJECTED:
                target = OrderStatus.REJECTED
            transition(session, order, target, detail)

        # A position opens once the entry is done (fully filled, or cancelled after a part).
        done = order.status in (OrderStatus.FILLED, OrderStatus.CANCELLED)
        if done and order.filled_quantity > 0 and order.avg_fill_price is not None:
            exists = session.scalar(select(Position.id).where(Position.order_id == order.id))
            if exists is None:
                _open_position(session, order, now)

        session.commit()
        return int((order.status, order.filled_quantity) != before)


# ---- positions --------------------------------------------------------------------


def _open_exchange_positions(
    session: Session, exchange: str, tenant_id: uuid.UUID | None
) -> list[uuid.UUID]:
    stmt = (
        select(Position.id)
        .join(Order, Order.id == Position.order_id)
        .where(Position.status == PositionStatus.OPEN, Order.exchange == exchange)
    )
    if tenant_id is not None:
        stmt = stmt.where(Position.tenant_id == tenant_id)
    return list(session.scalars(stmt).all())


def sync_positions(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    now: datetime | None = None,
    tenant_id: uuid.UUID | None = None,
) -> int:
    """Protect and update every open position on this exchange. Returns the number of fills."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        ids = _open_exchange_positions(session, adapter.name, tenant_id)
    fills = 0
    for position_id in ids:
        try:
            fills += _sync_one(session_factory, adapter, position_id, now)
        except ExchangeError:
            logger.exception("sync failed for position %s; retrying next pass", position_id)
    return fills


def _sync_one(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    position_id: uuid.UUID,
    now: datetime,
) -> int:
    with session_factory() as session:
        position = session.scalar(
            select(Position).where(Position.id == position_id).with_for_update()
        )
        if position is None or position.status != PositionStatus.OPEN:
            return 0
        order = session.get(Order, position.order_id)
        assert order is not None
        cid, symbol, side = order.client_order_id, position.symbol, Side(position.side)
        targets = tuple(Decimal(tp) for tp in position.take_profits)
        plan = plan_take_profits(position.quantity, targets, adapter.filters(symbol))

        fills: list[Fill] = []
        remaining = position.remaining_quantity
        for index in range(position.take_profits_hit, len(plan)):
            target, quantity = plan[index]
            tp = adapter.get_protective(take_profit_id(cid, index), symbol)
            if tp is None:
                adapter.place_take_profit(cid, index, symbol, side, target, quantity)
                continue
            if tp.triggered and tp.executed_qty > 0 and tp.avg_price is not None:
                qty = min(tp.executed_qty, remaining)
                fills.append(
                    Fill(
                        reason=CloseReason.TAKE_PROFIT,
                        price=tp.avg_price,
                        quantity=qty,
                        pnl=pnl(side, position.entry_price, tp.avg_price, qty),
                        target_index=index,
                    )
                )
                remaining -= qty

        sl_id = stepped_stop_id(cid, _stop_level(position))
        sl = adapter.get_protective(sl_id, symbol)
        if sl is None and remaining > 0:
            adapter.place_stop_loss(cid, symbol, side, position.stop_loss, algo_id=sl_id)
        elif sl is not None and sl.triggered and sl.executed_qty > 0 and sl.avg_price is not None:
            qty = min(sl.executed_qty, remaining)
            if qty > 0:
                fills.append(
                    Fill(
                        reason=stop_close_reason(side, position.entry_price, position.stop_loss),
                        price=sl.avg_price,
                        quantity=qty,
                        pnl=pnl(side, position.entry_price, sl.avg_price, qty),
                    )
                )

        for fill in fills:
            apply_fill(session, position, fill, now)

        level = position.take_profits_hit
        if (
            position.status == PositionStatus.OPEN
            and position.step_stop_after_tp
            and level > _stop_level(position)
        ):
            fills += _step_stop(session, adapter, position, cid, level, now)
        session.commit()

        if position.status == PositionStatus.CLOSED:
            _cancel_all_protection(adapter, cid, len(plan))
        return len(fills)


def _stop_level(position: Position) -> int:
    """Which stepped stop is in force: 0 the original, 1 the entry, 2 TP1, 3 TP2, ..."""
    stop = position.stop_loss
    if position.initial_stop_loss is None or stop == position.initial_stop_loss:
        return 0
    if stop == position.entry_price:
        return 1
    return [Decimal(tp) for tp in position.take_profits].index(stop) + 2


def _step_stop(
    session: Session,
    adapter: BinanceTestnetAdapter,
    position: Position,
    cid: str,
    level: int,
    now: datetime,
) -> list[Fill]:
    """Replace the stop order by the one of this level. Returns a fill if it had to close."""
    side = Side(position.side)
    targets = tuple(Decimal(tp) for tp in position.take_profits)
    new_stop = stepped_stop(position.entry_price, targets, level)
    new_id = stepped_stop_id(cid, level)
    passed = False
    # Already there when an earlier pass placed it but could not save the move.
    if adapter.get_protective(new_id, position.symbol) is None:
        # Binance allows one close-position stop per side, so the old one goes first.
        adapter.cancel_protective(stepped_stop_id(cid, _stop_level(position)))
        try:
            adapter.place_stop_loss(cid, position.symbol, side, new_stop, algo_id=new_id)
        except BinanceRequestError as exc:
            if exc.code != WOULD_TRIGGER_NOW:
                raise
            passed = True
    move_stop(session, position, new_stop, stop_note(level))
    if not passed:
        return []

    result = adapter.close_position_market(cid, position.symbol, side, position.remaining_quantity)
    if result is None or result.filled_quantity <= 0 or result.avg_fill_price is None:
        raise ExchangeError(f"stop of {cid} already passed, but the market close did not fill")
    qty = min(result.filled_quantity, position.remaining_quantity)
    fill = Fill(
        reason=stop_close_reason(side, position.entry_price, new_stop),
        price=result.avg_fill_price,
        quantity=qty,
        pnl=pnl(side, position.entry_price, result.avg_fill_price, qty),
    )
    apply_fill(session, position, fill, now)
    return [fill]


def _cancel_all_protection(adapter: BinanceTestnetAdapter, cid: str, targets: int) -> None:
    """Remove the protective orders that did not trigger (nothing left to protect)."""
    for level in range(max(targets, 1)):
        adapter.cancel_protective(stepped_stop_id(cid, level))
    for index in range(targets):
        adapter.cancel_protective(take_profit_id(cid, index))


# ---- emergency stop ---------------------------------------------------------------


def emergency_close(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    tenant_id: uuid.UUID,
    now: datetime | None = None,
) -> int:
    """Cancel the tenant's working entries and close its open positions on this exchange.

    Returns how many positions were closed. Safe to repeat."""
    now = now or datetime.now(UTC)
    # Working entries: cancel now (timeout 0); a partial fill opens a position, closed below.
    reconcile_entries(session_factory, adapter, timedelta(0), now, tenant_id)
    with session_factory() as session:
        ids = _open_exchange_positions(session, adapter.name, tenant_id)
    closed = 0
    for position_id in ids:
        try:
            closed += _close_one(session_factory, adapter, position_id, now)
        except ExchangeError:
            logger.exception("emergency close failed for position %s", position_id)
    return closed


def _close_one(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    position_id: uuid.UUID,
    now: datetime,
) -> int:
    with session_factory() as session:
        position = session.scalar(
            select(Position).where(Position.id == position_id).with_for_update()
        )
        if position is None or position.status != PositionStatus.OPEN:
            return 0
        order = session.get(Order, position.order_id)
        assert order is not None
        cid, side = order.client_order_id, Side(position.side)
        targets = len(position.take_profits)
        # Protection first, so a stop cannot fire on a position that is being closed.
        _cancel_all_protection(adapter, cid, targets)
        result = adapter.close_position_market(
            cid, position.symbol, side, position.remaining_quantity
        )
        if result is None or result.filled_quantity <= 0 or result.avg_fill_price is None:
            logger.error("emergency close of %s did not fill: %s", position_id, result)
            session.commit()
            return 0
        qty = min(result.filled_quantity, position.remaining_quantity)
        apply_fill(
            session,
            position,
            Fill(
                reason=CloseReason.MANUAL_CLOSE,
                price=result.avg_fill_price,
                quantity=qty,
                pnl=pnl(side, position.entry_price, result.avg_fill_price, qty),
            ),
            now,
        )
        session.commit()
        return int(position.status == PositionStatus.CLOSED)
