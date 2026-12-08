import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session

from app.db.models import Signal, SignalSource, Tenant


def _signal(tenant: Tenant, source_id: uuid.UUID, stop_loss: object) -> Signal:
    return Signal(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        source_id=source_id,
        external_message_id=str(uuid.uuid4()),
        content_hash="x",
        raw_text="x",
        received_at=datetime.now(UTC),
        status="RECEIVED",
        stop_loss=stop_loss,
    )


def _source_id(session: Session, tenant: Tenant) -> uuid.UUID:
    return session.query(SignalSource.id).filter_by(tenant_id=tenant.id).scalar()


def test_decimal_round_trip_is_exact(session: Session, tenant: Tenant) -> None:
    value = Decimal("0.0000123456789")
    signal = _signal(tenant, _source_id(session, tenant), value)
    session.add(signal)
    session.commit()
    session.expire_all()
    assert session.get(Signal, signal.id).stop_loss == value  # type: ignore[union-attr]


def test_float_is_refused(session: Session, tenant: Tenant) -> None:
    session.add(_signal(tenant, _source_id(session, tenant), 0.1))
    with pytest.raises(StatementError, match="float is not allowed"):
        session.flush()
