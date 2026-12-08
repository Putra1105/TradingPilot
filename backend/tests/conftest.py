import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.db.models import SignalSource, Tenant
from app.domain.enums import SourceKind
from tests.helpers import CHAT_ID


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    # Let SQLAlchemy own transactions so SAVEPOINTs work with pysqlite.
    @event.listens_for(engine, "connect")
    def _connect(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as session:
        yield session


def _create_tenant(session: Session, name: str) -> Tenant:
    tenant = Tenant(id=uuid.uuid4(), name=name)
    session.add(tenant)
    session.add(
        SignalSource(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            kind=SourceKind.TELEGRAM,
            external_chat_id=CHAT_ID,
            name="Test group",
            enabled=True,
        )
    )
    session.commit()
    return tenant


@pytest.fixture
def tenant(session: Session) -> Tenant:
    return _create_tenant(session, "Tenant A")


@pytest.fixture
def other_tenant(session: Session) -> Tenant:
    return _create_tenant(session, "Tenant B")
