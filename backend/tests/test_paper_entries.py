"""Paper entries wait for the real price to reach the zone (ADR 0010)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Order, Position, TradeEvent
from app.domain.enums import OrderStatus
from app.exchange.market_data import MarketDataProvider
from app.exchange.paper import PaperExchangeAdapter
from app.services.account import load_trading_context, waiting_entry_margin
from app.services.execution import execute_signal
from app.services.ingestion import ingest_message
from app.services.paper_entries import fill_paper_entries
from app.services.performance import source_performance
from tests.helpers import CONTEXT, INGESTION_CONFIG, VALID_LONG, VALID_SHORT, make_message

D = Decimal
DAY = timedelta(days=1)


class Market(MarketDataProvider):
    def __init__(self, **prices: str) -> None:
        self.prices = {s: D(p) for s, p in prices.items()}
        self.calls = 0

    def mark_prices(self, symbols: set[str]) -> dict[str, Decimal]:
        self.calls += 1
        return {s: p for s, p in self.prices.items() if s in symbols}


def _enter(session: Session, tenant_id, text: str = VALID_LONG) -> Order:
    result = ingest_message(session, make_message(tenant_id, text), INGESTION_CONFIG)
    session.commit()
    assert result.signal_id is not None
    order = execute_signal(
        session,
        tenant_id=tenant_id,
        signal_id=result.signal_id,
        adapter=PaperExchangeAdapter(),
        context=CONTEXT,
    )
    assert order is not None
    session.refresh(order)
    session.expunge(order)
    session.rollback()
    return order


def _state(session: Session) -> tuple[str, Position | None]:
    session.expire_all()
    status = session.scalar(select(Order.status))
    position = session.scalar(select(Position))
    if position is not None:
        session.expunge(position)
    session.rollback()
    assert status is not None
    return status, position


def test_entry_waits_at_the_near_edge_and_is_sized_there(session: Session, tenant) -> None:
    order = _enter(session, tenant.id)
    assert order.status == OrderStatus.SUBMITTED
    assert order.price == D("65500")  # top of 65000 - 65500
    # 1% of 10000 at risk between 65500 and the stop at 64000.
    assert order.quantity * (D("65500") - D("64000")) <= D("100")
    assert _state(session)[1] is None


@pytest.mark.parametrize(
    ("text", "symbol", "away", "reached"),
    [
        (VALID_LONG, "BTCUSDT", "65800", "65400"),
        (VALID_LONG, "BTCUSDT", "66100", "64500"),  # TP1 touched first: still waits
        (VALID_SHORT, "ETHUSDT", "3450", "3510"),
    ],
)
def test_fills_at_the_market_price_once_reached(
    session: Session,
    session_factory: sessionmaker[Session],
    tenant,
    text: str,
    symbol: str,
    away: str,
    reached: str,
) -> None:
    order = _enter(session, tenant.id, text)
    assert fill_paper_entries(session_factory, Market(**{symbol: away}), DAY) == 0
    assert _state(session) == (OrderStatus.SUBMITTED, None)

    assert fill_paper_entries(session_factory, Market(**{symbol: reached}), DAY) == 1
    status, position = _state(session)
    assert status == OrderStatus.FILLED and position is not None
    assert position.entry_price == D(reached)
    assert position.quantity == order.quantity
    # A second pass never opens a second position.
    assert fill_paper_entries(session_factory, Market(**{symbol: reached}), DAY) == 0


@pytest.mark.parametrize(
    ("text", "symbol", "mark"),
    [(VALID_LONG, "BTCUSDT", "64000"), (VALID_SHORT, "ETHUSDT", "3650")],
)
def test_cancelled_when_the_stop_is_already_passed(
    session: Session, session_factory: sessionmaker[Session], tenant, text, symbol, mark
) -> None:
    _enter(session, tenant.id, text)
    assert fill_paper_entries(session_factory, Market(**{symbol: mark}), DAY) == 1
    assert _state(session) == (OrderStatus.CANCELLED, None)
    payload = session.scalars(
        select(TradeEvent.payload).where(TradeEvent.to_state == OrderStatus.CANCELLED)
    ).one()
    assert payload["reason"] == "STOP_PASSED"


def test_without_a_price_it_waits_and_then_expires(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    _enter(session, tenant.id)
    assert fill_paper_entries(session_factory, Market(), DAY) == 0
    later = datetime.now(UTC) + DAY + timedelta(minutes=1)
    # Expired even though the price is in the zone now: too old to follow.
    assert fill_paper_entries(session_factory, Market(BTCUSDT="65300"), DAY, now=later) == 1
    assert _state(session) == (OrderStatus.CANCELLED, None)


def test_no_waiting_entry_makes_no_price_request(session_factory: sessionmaker[Session]) -> None:
    market = Market()
    assert fill_paper_entries(session_factory, market, DAY) == 0
    assert market.calls == 0


def test_waiting_entry_reserves_margin_until_it_ends(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    tenant_id = tenant.id
    order = _enter(session, tenant_id)
    reserved = order.quantity * D("65500") / order.leverage
    context = load_trading_context(session, tenant_id, Settings(_env_file=None))
    assert context.available_margin == context.balance - reserved
    session.commit()
    [stats] = source_performance(session, tenant_id)
    assert stats["waiting_entries"] == 1 and stats["unfilled_entries"] == 0
    session.rollback()

    fill_paper_entries(session_factory, Market(BTCUSDT="63000"), DAY)
    assert waiting_entry_margin(session, tenant_id) == 0
    [stats] = source_performance(session, tenant_id)
    assert stats["waiting_entries"] == 0 and stats["unfilled_entries"] == 1
