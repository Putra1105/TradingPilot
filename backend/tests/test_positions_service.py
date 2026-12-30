import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Position, Tenant, TradeEvent
from app.domain.enums import PositionStatus
from app.exchange.market_data import MarketDataProvider
from app.exchange.paper import PaperExchangeAdapter
from app.services.account import get_or_create_settings, load_trading_context
from app.services.execution import execute_signal
from app.services.ingestion import ingest_message
from app.services.positions import apply_mark_price, monitor_open_positions
from tests.helpers import CONTEXT, INGESTION_CONFIG, make_message

D = Decimal
DEFAULTS = Settings(_env_file=None)


class FixedPrices(MarketDataProvider):
    def __init__(self, prices: dict[str, Decimal]) -> None:
        self.prices = prices
        self.requested: list[set[str]] = []

    def mark_prices(self, symbols: set[str]) -> dict[str, Decimal]:
        self.requested.append(set(symbols))
        return {s: p for s, p in self.prices.items() if s in symbols}


def _open_btc_long(session: Session, tenant: Tenant, message_id: str = "1") -> Position:
    """VALID_LONG: entry 65250 (zone mid), SL 64000, TP 66000 / 67000, 0.08 BTC."""
    result = ingest_message(
        session, make_message(tenant.id, message_id=message_id), INGESTION_CONFIG
    )
    session.commit()
    execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=result.signal_id,  # type: ignore[arg-type]
        adapter=PaperExchangeAdapter(instant_fill=True),
        context=CONTEXT,
    )
    position = session.scalar(select(Position).where(Position.signal_id == result.signal_id))
    assert position is not None
    return position


def test_filled_order_opens_a_position(session: Session, tenant: Tenant) -> None:
    position = _open_btc_long(session, tenant)
    assert position.status == PositionStatus.OPEN
    assert position.entry_price == D("65250")
    assert position.quantity == position.remaining_quantity == D("0.08")
    assert position.take_profits == ["66000", "67000"]
    events = session.scalars(select(TradeEvent.to_state).where(TradeEvent.entity_id == position.id))
    assert list(events) == [PositionStatus.OPEN]


def test_take_profits_then_close(session: Session, tenant: Tenant) -> None:
    position = _open_btc_long(session, tenant)

    [tp1] = apply_mark_price(session, position, D("66100"))
    assert tp1.quantity == D("0.04") and tp1.pnl == D("30")  # (66000 - 65250) * 0.04
    assert position.status == PositionStatus.OPEN and position.take_profits_hit == 1
    assert position.last_mark_price == D("66100")

    [tp2] = apply_mark_price(session, position, D("67000"))
    assert tp2.pnl == D("70")  # (67000 - 65250) * 0.04
    assert position.status == PositionStatus.CLOSED
    assert position.close_reason == "TAKE_PROFIT"
    assert position.realized_pnl == D("100")
    assert position.closed_at is not None
    session.commit()

    states = session.scalars(
        select(TradeEvent.to_state)
        .where(TradeEvent.entity_id == position.id)
        .order_by(TradeEvent.created_at)
    )
    assert list(states) == ["OPEN", "OPEN", "CLOSED"]


def test_stop_loss_after_partial_take_profit(session: Session, tenant: Tenant) -> None:
    position = _open_btc_long(session, tenant)
    apply_mark_price(session, position, D("66000"))
    [sl] = apply_mark_price(session, position, D("63900"))
    assert sl.reason == "STOP_LOSS" and sl.quantity == D("0.04")
    assert position.realized_pnl == D("30") + D("-50")
    assert position.close_reason == "STOP_LOSS"
    # A closed position only records the price; nothing more is filled.
    assert apply_mark_price(session, position, D("70000")) == []


def test_realized_pnl_moves_the_paper_balance(session: Session, tenant: Tenant) -> None:
    position = _open_btc_long(session, tenant)
    context = load_trading_context(session, tenant.id, DEFAULTS)
    # Margin held: 0.08 * 65250 / 10x = 522.
    assert context.balance == D("10000")
    assert context.available_margin == D("10000") - D("522")

    apply_mark_price(session, position, D("63000"))  # stop: (64000 - 65250) * 0.08 = -100
    session.commit()
    context = load_trading_context(session, tenant.id, DEFAULTS)
    assert context.balance == D("9900")
    assert context.available_margin == D("9900")


def test_monitor_prices_each_symbol_once(
    session_factory: sessionmaker[Session], session: Session, tenant: Tenant
) -> None:
    first = _open_btc_long(session, tenant, "1")
    session.rollback()
    prices = FixedPrices({"BTCUSDT": D("66500")})

    assert monitor_open_positions(session_factory, prices) == 1
    assert prices.requested == [{"BTCUSDT"}]
    session.expire_all()
    refreshed = session.get(Position, first.id)
    assert refreshed is not None and refreshed.take_profits_hit == 1
    assert refreshed.last_mark_price == D("66500")


def test_monitor_skips_unpriced_symbols(
    session_factory: sessionmaker[Session], session: Session, tenant: Tenant
) -> None:
    position = _open_btc_long(session, tenant)
    session.rollback()
    assert monitor_open_positions(session_factory, FixedPrices({})) == 0
    session.expire_all()
    assert session.get(Position, position.id).last_mark_price is None  # type: ignore[union-attr]


def test_monitor_with_no_open_positions_makes_no_request(
    session_factory: sessionmaker[Session],
) -> None:
    prices = FixedPrices({"BTCUSDT": D("1")})
    assert monitor_open_positions(session_factory, prices) == 0
    assert prices.requested == []


def test_positions_are_tenant_scoped(
    session: Session, tenant: Tenant, other_tenant: Tenant
) -> None:
    _open_btc_long(session, tenant)
    context = load_trading_context(session, other_tenant.id, DEFAULTS)
    assert context.available_margin == context.balance  # other tenant's margin is untouched
    assert uuid.UUID(str(other_tenant.id)) != tenant.id


def test_breakeven_rule_moves_stop_and_closes_at_entry(session: Session, tenant: Tenant) -> None:
    settings = get_or_create_settings(session, tenant.id, DEFAULTS)
    settings.step_stop_after_tp = True
    session.commit()
    position = _open_btc_long(session, tenant)
    assert position.step_stop_after_tp is True
    assert position.initial_stop_loss == D("64000")

    apply_mark_price(session, position, D("66100"))  # TP1
    assert position.stop_loss == D("65250")
    assert position.initial_stop_loss == D("64000")

    [fill] = apply_mark_price(session, position, D("65200"))
    assert fill.reason == "BREAKEVEN" and fill.pnl == 0
    assert position.status == PositionStatus.CLOSED
    assert position.close_reason == "BREAKEVEN"
    assert position.realized_pnl == D("30")  # only the TP1 share
    session.commit()

    payloads = session.scalars(
        select(TradeEvent.payload)
        .where(TradeEvent.entity_id == position.id)
        .order_by(TradeEvent.created_at)
    ).all()
    moved = [p for p in payloads if p and p.get("reason") == "STOP_MOVED"]
    assert moved == [
        {
            "reason": "STOP_MOVED",
            "from_stop": "64000",
            "to_stop": "65250",
            "note": "TP1 hit: stop moved to entry",
        }
    ]


def test_settings_change_does_not_touch_open_positions(session: Session, tenant: Tenant) -> None:
    settings = get_or_create_settings(session, tenant.id, DEFAULTS)
    settings.step_stop_after_tp = False
    session.commit()
    position = _open_btc_long(session, tenant)
    settings.step_stop_after_tp = True
    session.commit()

    apply_mark_price(session, position, D("66100"))  # TP1
    assert position.stop_loss == D("64000")
