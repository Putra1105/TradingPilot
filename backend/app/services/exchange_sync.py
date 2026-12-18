"""Keep testnet orders and positions in step with the exchange.

Run every monitor pass when EXECUTION_MODE=TESTNET:
- reconcile_entries: entry orders still working on the exchange (SUBMITTED / partly
  filled). A fill opens the position; an entry not filled within the timeout is cancelled.
- sync_positions: for every open testnet position, make sure its stop loss and take-profit
  orders exist (placing any that are missing, so a failed placement is retried), and turn
  the ones Binance executed into position fills at the real price and quantity.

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
from app.domain.positions import CloseReason, Fill, pnl
from app.exchange.base import ExchangeError
from app.exchange.binance_testnet import (
    BinanceTestnetAdapter,
    plan_take_profits,
    stop_loss_id,
    take_profit_id,
)
from app.services.events import transition
from app.services.execution import _open_position
from app.services.positions import apply_fill

logger = logging.getLogger(__name__)

_WORKING = (OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# ---- entries ----------------------------------------------------------------------


def reconcile_entries(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    entry_timeout: timedelta,
    now: datetime | None = None,
) -> int:
    """Update working entry orders from the exchange. Returns how many changed."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        ids = session.scalars(
            select(Order.id).where(Order.exchange == adapter.name, Order.status.in_(_WORKING))
        ).all()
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


def sync_positions(
    session_factory: sessionmaker[Session],
    adapter: BinanceTestnetAdapter,
    now: datetime | None = None,
) -> int:
    """Protect and update every open testnet position. Returns the number of fills."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        ids = session.scalars(
            select(Position.id)
            .join(Order, Order.id == Position.order_id)
            .where(Position.status == PositionStatus.OPEN, Order.exchange == adapter.name)
        ).all()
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

        sl = adapter.get_protective(stop_loss_id(cid), symbol)
        if sl is None and remaining > 0:
            adapter.place_stop_loss(cid, symbol, side, position.stop_loss)
        elif sl is not None and sl.triggered and sl.executed_qty > 0 and sl.avg_price is not None:
            qty = min(sl.executed_qty, remaining)
            if qty > 0:
                fills.append(
                    Fill(
                        reason=CloseReason.STOP_LOSS,
                        price=sl.avg_price,
                        quantity=qty,
                        pnl=pnl(side, position.entry_price, sl.avg_price, qty),
                    )
                )

        for fill in fills:
            apply_fill(session, position, fill, now)
        session.commit()

        if position.status == PositionStatus.CLOSED:
            # Nothing left to protect: remove the orders that did not trigger.
            adapter.cancel_protective(stop_loss_id(cid))
            for index in range(len(plan)):
                adapter.cancel_protective(take_profit_id(cid, index))
        return len(fills)
