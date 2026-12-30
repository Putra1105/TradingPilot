"""Fill waiting paper entries when the market really trades in their zone (ADR 0010).

A paper entry is a LIMIT order at the edge of the signal's zone that the price meets first
(LONG: the top, SHORT: the bottom). Every monitor pass compares it with the mark price:
- at or better than the limit: filled at that mark price, and the position opens;
- at or past the stop loss: cancelled, the setup is already broken;
- not reached within the timeout: cancelled.
Without a price nothing is filled. Everything is in the database, so a restart loses nothing.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Order
from app.domain.enums import OrderStatus, Side
from app.exchange.market_data import MarketDataProvider
from app.exchange.paper import PaperExchangeAdapter
from app.services.events import transition
from app.services.execution import _as_utc, _open_position

logger = logging.getLogger(__name__)

ENTRY_EXPIRED = "ENTRY_EXPIRED"
STOP_PASSED = "STOP_PASSED"


def fill_paper_entries(
    session_factory: sessionmaker[Session],
    market_data: MarketDataProvider,
    timeout: timedelta,
    now: datetime | None = None,
) -> int:
    """One pass over every waiting paper entry (all tenants). Returns how many changed."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        rows = session.execute(
            select(Order.id, Order.symbol).where(
                Order.exchange == PaperExchangeAdapter.name,
                Order.status == OrderStatus.SUBMITTED,
            )
        ).all()
    if not rows:
        return 0
    prices = market_data.mark_prices({symbol for _, symbol in rows})
    return sum(
        _update_one(session_factory, order_id, prices.get(symbol), timeout, now)
        for order_id, symbol in rows
    )


def _update_one(
    session_factory: sessionmaker[Session],
    order_id: uuid.UUID,
    mark: Decimal | None,
    timeout: timedelta,
    now: datetime,
) -> int:
    with session_factory() as session:
        order = session.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None or order.status != OrderStatus.SUBMITTED or order.price is None:
            return 0
        long = Side(order.side) is Side.LONG
        reason = None
        if now - _as_utc(order.created_at) > timeout:
            reason = ENTRY_EXPIRED
        elif mark is None:
            return 0
        elif mark <= order.stop_loss if long else mark >= order.stop_loss:
            reason = STOP_PASSED

        if reason is not None:
            detail = {"reason": reason, "mark_price": None if mark is None else str(mark)}
            transition(session, order, OrderStatus.CANCELLED, detail)
        elif mark <= order.price if long else mark >= order.price:
            order.filled_quantity = order.quantity
            order.avg_fill_price = mark
            transition(
                session,
                order,
                OrderStatus.FILLED,
                {
                    "filled_quantity": str(order.quantity),
                    "avg_fill_price": str(mark),
                    "limit_price": str(order.price),
                },
            )
            _open_position(session, order, now)
        else:
            return 0
        status, symbol = order.status, order.symbol
        session.commit()
    logger.info("paper entry %s %s: %s at %s %s", order_id, symbol, status, mark, reason or "")
    return 1
