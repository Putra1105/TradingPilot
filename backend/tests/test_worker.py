import contextlib

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Order, Signal, Tenant
from app.domain.enums import OrderStatus, SignalStatus
from app.exchange.base import ExchangeUnavailable
from app.exchange.paper import PaperExchangeAdapter
from app.services.ingestion import IngestionOutcome
from app.workers.signal_worker import process_message, resume_unfinished
from tests.helpers import make_message
from tests.test_execution import ScriptedAdapter

SETTINGS = Settings(_env_file=None)


def test_process_message_ingests_and_executes(
    session_factory: sessionmaker[Session], session: Session, tenant: Tenant
) -> None:
    outcome = process_message(
        session_factory, make_message(tenant.id), PaperExchangeAdapter(instant_fill=True), SETTINGS
    )
    assert outcome is IngestionOutcome.ACCEPTED
    order = session.scalar(select(Order))
    assert order is not None and order.status == OrderStatus.FILLED


def test_resume_finishes_stuck_signal(
    session_factory: sessionmaker[Session], session: Session, tenant: Tenant
) -> None:
    adapter = ScriptedAdapter(ExchangeUnavailable("timeout"))
    with contextlib.suppress(ExchangeUnavailable):
        process_message(session_factory, make_message(tenant.id), adapter, SETTINGS)

    assert resume_unfinished(session_factory, adapter, SETTINGS) == 1
    session.expire_all()
    signal = session.scalar(select(Signal))
    assert signal is not None and signal.status == SignalStatus.EXECUTED
    assert len(session.scalars(select(Order)).all()) == 1
    session.rollback()  # tests share one SQLite connection; end our read transaction
    assert resume_unfinished(session_factory, adapter, SETTINGS) == 0
