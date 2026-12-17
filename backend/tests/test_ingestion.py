from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Signal, SignalSource, Tenant, TradeEvent
from app.domain.enums import SignalStatus
from app.services.ingestion import IngestionOutcome, ingest_message
from tests.helpers import INGESTION_CONFIG, make_message


def _events(session: Session, signal_id: object) -> list[tuple[str | None, str]]:
    rows = session.scalars(
        select(TradeEvent).where(TradeEvent.entity_id == signal_id).order_by(TradeEvent.created_at)
    )
    return [(e.from_state, e.to_state) for e in rows]


def test_accepts_valid_signal_and_records_events(session: Session, tenant: Tenant) -> None:
    result = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    session.commit()

    assert result.outcome is IngestionOutcome.ACCEPTED
    signal = session.get(Signal, result.signal_id)
    assert signal is not None
    assert signal.status == SignalStatus.ACCEPTED
    assert signal.symbol == "BTCUSDT"
    assert signal.take_profits == ["66000", "67000"]
    assert _events(session, signal.id) == [
        (None, SignalStatus.RECEIVED),
        (SignalStatus.RECEIVED, SignalStatus.ACCEPTED),
    ]


def test_drops_message_from_untrusted_chat(session: Session, tenant: Tenant) -> None:
    result = ingest_message(session, make_message(tenant.id, chat_id="-999"), INGESTION_CONFIG)
    assert result.outcome is IngestionOutcome.UNKNOWN_SOURCE
    assert session.scalar(select(Signal)) is None


def test_drops_message_from_disabled_source(session: Session, tenant: Tenant) -> None:
    source = session.scalar(select(SignalSource).where(SignalSource.tenant_id == tenant.id))
    assert source is not None
    source.enabled = False
    session.commit()
    result = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    assert result.outcome is IngestionOutcome.UNKNOWN_SOURCE


def test_source_of_another_tenant_is_not_trusted(
    session: Session, tenant: Tenant, other_tenant: Tenant
) -> None:
    # Both tenants trust the same chat id, but each signal stays with its own tenant.
    a = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    b = ingest_message(session, make_message(other_tenant.id), INGESTION_CONFIG)
    session.commit()
    assert a.outcome is b.outcome is IngestionOutcome.ACCEPTED
    assert session.get(Signal, a.signal_id).tenant_id == tenant.id  # type: ignore[union-attr]
    assert session.get(Signal, b.signal_id).tenant_id == other_tenant.id  # type: ignore[union-attr]


def test_same_message_id_is_a_noop(session: Session, tenant: Tenant) -> None:
    first = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    session.commit()
    again = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    assert again.outcome is IngestionOutcome.DUPLICATE_MESSAGE
    assert again.signal_id == first.signal_id
    assert len(session.scalars(select(Signal)).all()) == 1


def test_reposted_text_within_window_is_rejected(session: Session, tenant: Tenant) -> None:
    now = datetime.now(UTC)
    ingest_message(session, make_message(tenant.id, received_at=now), INGESTION_CONFIG)
    session.commit()
    repost = ingest_message(
        session,
        make_message(tenant.id, message_id="2", received_at=now + timedelta(minutes=1)),
        INGESTION_CONFIG,
    )
    assert repost.outcome is IngestionOutcome.REJECTED
    assert repost.reject_code == "DUPLICATE_CONTENT"


def test_reposted_text_after_window_is_accepted(session: Session, tenant: Tenant) -> None:
    now = datetime.now(UTC)
    ingest_message(session, make_message(tenant.id, received_at=now), INGESTION_CONFIG)
    session.commit()
    later = ingest_message(
        session,
        make_message(tenant.id, message_id="2", received_at=now + timedelta(hours=1)),
        INGESTION_CONFIG,
    )
    assert later.outcome is IngestionOutcome.ACCEPTED


def test_unparseable_signal_is_stored_as_rejected(session: Session, tenant: Tenant) -> None:
    result = ingest_message(
        session, make_message(tenant.id, text="#BTCUSDT LONG\nEntry: 1\nSL: 0.5"), INGESTION_CONFIG
    )
    session.commit()
    signal = session.get(Signal, result.signal_id)
    assert result.outcome is IngestionOutcome.REJECTED
    assert signal is not None and signal.reject_code == "NO_TAKE_PROFIT"
    assert _events(session, signal.id)[-1] == (SignalStatus.RECEIVED, SignalStatus.REJECTED)


def test_wrong_side_stop_loss_is_rejected(session: Session, tenant: Tenant) -> None:
    text = "#BTCUSDT LONG\nEntry: 65000\nSL: 66000\nTP: 67000"
    result = ingest_message(session, make_message(tenant.id, text=text), INGESTION_CONFIG)
    assert result.reject_code == "STOP_LOSS_WRONG_SIDE"


def test_leverage_above_limit_is_rejected(session: Session, tenant: Tenant) -> None:
    config = replace(INGESTION_CONFIG, limits=replace(INGESTION_CONFIG.limits, max_leverage=5))
    result = ingest_message(session, make_message(tenant.id), config)
    assert result.reject_code == "LEVERAGE_EXCEEDED"


def test_old_signal_is_rejected_as_stale(session: Session, tenant: Tenant) -> None:
    sent = datetime.now(UTC) - INGESTION_CONFIG.max_signal_age - timedelta(seconds=1)
    result = ingest_message(session, make_message(tenant.id, received_at=sent), INGESTION_CONFIG)
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reject_code == "STALE_SIGNAL"


NO_STOP_SIGNAL = "#BTCUSDT LONG\nEntry: 65000\nTP: 66000"


def test_signal_without_stop_is_rejected_unless_default_is_on(
    session: Session, tenant: Tenant
) -> None:
    off = ingest_message(session, make_message(tenant.id, text=NO_STOP_SIGNAL), INGESTION_CONFIG)
    assert off.outcome is IngestionOutcome.REJECTED and off.reject_code == "NO_STOP_LOSS"

    config = replace(INGESTION_CONFIG, default_stop_loss_pct=Decimal("2"))
    on = ingest_message(
        session, make_message(tenant.id, text=NO_STOP_SIGNAL + " 67000", message_id="2"), config
    )
    session.commit()
    assert on.outcome is IngestionOutcome.ACCEPTED
    signal = session.get(Signal, on.signal_id)
    assert signal is not None
    assert signal.stop_loss == Decimal("63700")
    assert signal.stop_loss_is_default is True
