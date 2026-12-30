import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Order, Signal, Tenant, TradeEvent
from app.domain.enums import OrderStatus, SignalStatus
from app.exchange.base import (
    ExchangeAdapter,
    ExchangeError,
    ExchangeUnavailable,
    OrderRequest,
    OrderResult,
)
from app.exchange.factory import LiveTradingForbidden
from app.exchange.paper import PaperExchangeAdapter
from app.services.execution import (
    SignalNotExecutable,
    SignalNotFound,
    client_order_id_for,
    execute_signal,
)
from app.services.ingestion import ingest_message
from tests.helpers import BALANCE, CONTEXT, INGESTION_CONFIG, make_message


class ScriptedAdapter(ExchangeAdapter):
    """Raises the queued errors first, then delegates to a paper adapter."""

    name = "scripted"
    is_live = False

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.calls: list[str] = []
        self.paper = PaperExchangeAdapter(instant_fill=True)

    def place_order(self, request: OrderRequest) -> OrderResult:
        self.calls.append(request.client_order_id)
        if self.errors:
            raise self.errors.pop(0)
        return self.paper.place_order(request)

    def get_order(self, client_order_id: str) -> OrderResult | None:
        return self.paper.get_order(client_order_id)


class LiveAdapter(PaperExchangeAdapter):
    is_live = True


def _accepted_signal(session: Session, tenant: Tenant) -> uuid.UUID:
    result = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    session.commit()
    assert result.signal_id is not None
    return result.signal_id


def _execute(
    session: Session,
    tenant_id: uuid.UUID,
    signal_id: uuid.UUID,
    adapter: ExchangeAdapter,
    balance: Decimal = BALANCE,
    now: datetime | None = None,
) -> Order | None:
    context = replace(CONTEXT, balance=balance, available_margin=balance)
    return execute_signal(
        session,
        tenant_id=tenant_id,
        signal_id=signal_id,
        adapter=adapter,
        context=context,
        now=now,
    )


def _order_states(session: Session, order_id: uuid.UUID) -> list[str]:
    rows = session.scalars(
        select(TradeEvent.to_state)
        .where(TradeEvent.entity_id == order_id)
        .order_by(TradeEvent.created_at)
    )
    return list(rows)


def test_executes_accepted_signal(session: Session, tenant: Tenant) -> None:
    signal_id = _accepted_signal(session, tenant)
    order = _execute(session, tenant.id, signal_id, PaperExchangeAdapter(instant_fill=True))

    assert order is not None
    assert order.status == OrderStatus.FILLED
    assert order.is_paper is True
    assert order.client_order_id == client_order_id_for(signal_id)
    assert len(order.client_order_id) <= 36
    assert order.quantity == Decimal("0.08")
    assert order.avg_fill_price == Decimal("65250")
    assert session.get(Signal, signal_id).status == SignalStatus.EXECUTED  # type: ignore[union-attr]
    assert _order_states(session, order.id) == [
        OrderStatus.PENDING,
        OrderStatus.SUBMITTED,
        OrderStatus.FILLED,
    ]


def test_second_execution_is_idempotent(session: Session, tenant: Tenant) -> None:
    signal_id = _accepted_signal(session, tenant)
    adapter = ScriptedAdapter()
    first = _execute(session, tenant.id, signal_id, adapter)
    second = _execute(session, tenant.id, signal_id, adapter)

    assert first is not None and second is not None
    assert first.id == second.id
    assert adapter.calls == [first.client_order_id]
    assert len(session.scalars(select(Order)).all()) == 1


def test_unknown_exchange_outcome_leaves_order_pending_then_resumes(
    session: Session, tenant: Tenant
) -> None:
    signal_id = _accepted_signal(session, tenant)
    adapter = ScriptedAdapter(ExchangeUnavailable("timeout"))

    with pytest.raises(ExchangeUnavailable):
        _execute(session, tenant.id, signal_id, adapter)
    pending = session.scalar(select(Order))
    assert pending is not None and pending.status == OrderStatus.PENDING

    resumed = _execute(session, tenant.id, signal_id, adapter)
    assert resumed is not None and resumed.status == OrderStatus.FILLED
    assert resumed.id == pending.id
    assert adapter.calls == [pending.client_order_id, pending.client_order_id]


def test_exchange_error_fails_order_and_signal(session: Session, tenant: Tenant) -> None:
    signal_id = _accepted_signal(session, tenant)
    order = _execute(session, tenant.id, signal_id, ScriptedAdapter(ExchangeError("bad symbol")))

    assert order is not None and order.status == OrderStatus.FAILED
    assert session.get(Signal, signal_id).status == SignalStatus.FAILED  # type: ignore[union-attr]


def test_risk_recheck_at_execution_fails_signal(session: Session, tenant: Tenant) -> None:
    signal_id = _accepted_signal(session, tenant)
    order = _execute(
        session, tenant.id, signal_id, PaperExchangeAdapter(instant_fill=True), balance=Decimal(0)
    )

    assert order is None
    signal = session.get(Signal, signal_id)
    assert signal is not None and signal.status == SignalStatus.FAILED
    assert session.scalar(select(Order)) is None


def test_live_adapter_is_refused(session: Session, tenant: Tenant) -> None:
    signal_id = _accepted_signal(session, tenant)
    with pytest.raises(LiveTradingForbidden):
        _execute(session, tenant.id, signal_id, LiveAdapter())
    assert session.scalar(select(Order)) is None


def test_other_tenant_cannot_execute(
    session: Session, tenant: Tenant, other_tenant: Tenant
) -> None:
    signal_id = _accepted_signal(session, tenant)
    with pytest.raises(SignalNotFound):
        _execute(session, other_tenant.id, signal_id, PaperExchangeAdapter(instant_fill=True))


def test_rejected_signal_is_not_executable(session: Session, tenant: Tenant) -> None:
    result = ingest_message(
        session, make_message(tenant.id, text="#BTCUSDT LONG\nEntry: 1"), INGESTION_CONFIG
    )
    session.commit()
    assert result.signal_id is not None
    with pytest.raises(SignalNotExecutable):
        _execute(session, tenant.id, result.signal_id, PaperExchangeAdapter(instant_fill=True))


def test_stale_signal_is_not_opened(session: Session, tenant: Tenant) -> None:
    signal_id = _accepted_signal(session, tenant)
    later = datetime.now(UTC) + INGESTION_CONFIG.max_signal_age + timedelta(seconds=1)
    adapter = ScriptedAdapter()

    assert _execute(session, tenant.id, signal_id, adapter, now=later) is None
    signal = session.get(Signal, signal_id)
    assert signal is not None and signal.status == SignalStatus.FAILED
    assert adapter.calls == []


def test_pending_order_is_still_resumed_when_stale(session: Session, tenant: Tenant) -> None:
    # The order may already exist on the exchange, so it must be reconciled, not abandoned.
    signal_id = _accepted_signal(session, tenant)
    adapter = ScriptedAdapter(ExchangeUnavailable("timeout"))
    with pytest.raises(ExchangeUnavailable):
        _execute(session, tenant.id, signal_id, adapter)

    later = datetime.now(UTC) + timedelta(hours=1)
    order = _execute(session, tenant.id, signal_id, adapter, now=later)
    assert order is not None and order.status == OrderStatus.FILLED
