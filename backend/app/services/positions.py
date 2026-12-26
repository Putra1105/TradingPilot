"""Apply mark prices to open paper positions: take-profit and stop-loss fills, PnL.

Positions of an exchange adapter (testnet) only get their mark price recorded here; their
fills come from the exchange itself (services/exchange_sync.py)."""

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Order, Position
from app.domain.enums import PositionStatus, Side
from app.domain.positions import (
    CloseReason,
    Fill,
    PositionSnapshot,
    evaluate_mark_price,
    stop_after_fills,
)
from app.exchange.market_data import MarketDataProvider
from app.services.events import transition

logger = logging.getLogger(__name__)


def snapshot_of(position: Position) -> PositionSnapshot:
    return PositionSnapshot(
        side=Side(position.side),
        entry_price=position.entry_price,
        quantity=position.quantity,
        remaining_quantity=position.remaining_quantity,
        stop_loss=position.stop_loss,
        take_profits=tuple(Decimal(tp) for tp in position.take_profits),
        take_profits_hit=position.take_profits_hit,
        leverage=position.leverage,
        step_stop_after_tp=bool(position.step_stop_after_tp),
    )


def apply_fill(session: Session, position: Position, fill: Fill, now: datetime) -> None:
    position.remaining_quantity -= fill.quantity
    position.realized_pnl += fill.pnl
    if fill.target_index is not None:
        position.take_profits_hit = fill.target_index + 1

    closed = position.remaining_quantity <= 0
    if closed:
        position.close_reason = fill.reason
        position.closed_at = now
    transition(
        session,
        position,
        PositionStatus.CLOSED if closed else PositionStatus.OPEN,
        {
            "reason": fill.reason,
            "target": None if fill.target_index is None else fill.target_index + 1,
            "price": str(fill.price),
            "quantity": str(fill.quantity),
            "pnl": str(fill.pnl),
            "remaining_quantity": str(position.remaining_quantity),
        },
    )


def apply_mark_price(
    session: Session,
    position: Position,
    mark: Decimal,
    now: datetime | None = None,
    *,
    simulate: bool = True,
) -> list[Fill]:
    """Record the mark price and any fills it triggers. The caller commits.

    simulate=False only records the price (the exchange reports the fills)."""
    now = now or datetime.now(UTC)
    position.last_mark_price = mark
    position.last_mark_at = now
    if position.status != PositionStatus.OPEN or not simulate:
        return []
    snapshot = snapshot_of(position)
    fills = evaluate_mark_price(snapshot, mark)
    for fill in fills:
        apply_fill(session, position, fill, now)
    new_stop = stop_after_fills(snapshot, fills)
    if new_stop is not None:
        move_stop(session, position, new_stop, stop_note(position.take_profits_hit))
    return fills


def stop_note(targets_hit: int) -> str:
    where = "entry" if targets_hit == 1 else f"TP{targets_hit - 1}"
    return f"TP{targets_hit} hit: stop moved to {where}"


def move_stop(session: Session, position: Position, new_stop: Decimal, why: str) -> None:
    """Change the stop of an open position and record it as a trade event."""
    old = position.stop_loss
    if position.initial_stop_loss is None:
        position.initial_stop_loss = old
    position.stop_loss = new_stop
    transition(
        session,
        position,
        PositionStatus.OPEN,
        {
            "reason": "STOP_MOVED",
            "from_stop": str(old),
            "to_stop": str(new_stop),
            "note": why,
        },
    )


def monitor_open_positions(
    session_factory: sessionmaker[Session], market_data: MarketDataProvider
) -> int:
    """One pass over every open position (all tenants). Returns the number of fills."""
    with session_factory() as session:
        rows = session.execute(
            select(Position.id, Position.symbol, Order.exchange)
            .join(Order, Order.id == Position.order_id)
            .where(Position.status == PositionStatus.OPEN)
        ).all()
    if not rows:
        return 0

    prices = market_data.mark_prices({symbol for _, symbol, _ in rows})
    fills = 0
    for position_id, symbol, exchange in rows:
        mark = prices.get(symbol)
        if mark is None:
            continue
        fills += _update_one(session_factory, position_id, mark, simulate=exchange == "paper")
    return fills


def _update_one(
    session_factory: sessionmaker[Session],
    position_id: uuid.UUID,
    mark: Decimal,
    *,
    simulate: bool = True,
) -> int:
    with session_factory() as session:
        position = session.scalar(
            select(Position).where(Position.id == position_id).with_for_update()
        )
        if position is None:
            return 0
        fills = apply_mark_price(session, position, mark, simulate=simulate)
        session.commit()
    for fill in fills:
        logger.info(
            "position %s %s %s: %s %s @ %s pnl %s",
            position_id,
            position.symbol,
            position.side,
            "TP" + str(fill.target_index + 1)
            if fill.reason == CloseReason.TAKE_PROFIT
            else fill.reason,
            fill.quantity,
            fill.price,
            fill.pnl,
        )
    return len(fills)
