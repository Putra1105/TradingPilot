import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import app
from app.db.models import Tenant
from app.db.session import get_db
from app.exchange.paper import PaperExchangeAdapter
from app.services.execution import execute_signal
from app.services.ingestion import ingest_message
from tests.helpers import BALANCE, INGESTION_CONFIG, LIMITS, make_message


@pytest.fixture
def client(session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    def _get_db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def executed_signal_id(session: Session, tenant: Tenant) -> uuid.UUID:
    result = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    session.commit()
    assert result.signal_id is not None
    execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=result.signal_id,
        adapter=PaperExchangeAdapter(),
        limits=LIMITS,
        balance=BALANCE,
        max_signal_age=INGESTION_CONFIG.max_signal_age,
    )
    return result.signal_id


def test_health_reports_paper_mode(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body == {"status": "ok", "paper_trading_enabled": True, "live_trading_enabled": False}


def test_tenant_header_required(client: TestClient) -> None:
    assert client.get("/api/v1/signals").status_code == 422
    assert client.get("/api/v1/signals", headers={"X-Tenant-ID": "nope"}).status_code == 422
    missing = client.get("/api/v1/signals", headers={"X-Tenant-ID": str(uuid.uuid4())})
    assert missing.status_code == 404


def test_signal_detail_with_order_and_events(
    client: TestClient, tenant: Tenant, executed_signal_id: uuid.UUID
) -> None:
    headers = {"X-Tenant-ID": str(tenant.id)}
    listing = client.get("/api/v1/signals", headers=headers).json()
    assert [s["id"] for s in listing] == [str(executed_signal_id)]

    detail = client.get(f"/api/v1/signals/{executed_signal_id}", headers=headers).json()
    assert detail["status"] == "EXECUTED"
    assert detail["stop_loss"] == "64000"  # Decimal serialised as string
    assert detail["order"]["status"] == "FILLED"
    assert Decimal(detail["order"]["quantity"]) == Decimal("0.08")
    assert [e["to_state"] for e in detail["events"]][-1] == "EXECUTED"
    assert len(detail["events"]) == 6

    orders = client.get("/api/v1/orders", headers=headers).json()
    assert len(orders) == 1 and orders[0]["is_paper"] is True


def test_other_tenant_sees_nothing(
    client: TestClient, other_tenant: Tenant, executed_signal_id: uuid.UUID
) -> None:
    headers = {"X-Tenant-ID": str(other_tenant.id)}
    assert client.get("/api/v1/signals", headers=headers).json() == []
    assert client.get("/api/v1/orders", headers=headers).json() == []
    response = client.get(f"/api/v1/signals/{executed_signal_id}", headers=headers)
    assert response.status_code == 404
