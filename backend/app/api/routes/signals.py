"""Read-only views. Signals are ingested and executed by the worker, never in a request."""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.api.deps import DbSession, TenantId
from app.db.models import Order, Signal, SignalSource, TradeEvent
from app.schemas.api import OrderOut, SignalDetailOut, SignalOut, TradeEventOut

router = APIRouter(prefix="/api/v1", tags=["signals"])

Limit = Annotated[int, Query(ge=1, le=200)]


@router.get("/signals", response_model=list[SignalOut])
def list_signals(
    db: DbSession,
    tenant_id: TenantId,
    limit: Limit = 50,
    signal_status: Annotated[str | None, Query(alias="status", max_length=32)] = None,
) -> list[SignalOut]:
    stmt = (
        select(Signal, SignalSource.name)
        .join(SignalSource, SignalSource.id == Signal.source_id)
        .where(Signal.tenant_id == tenant_id)
    )
    if signal_status:
        stmt = stmt.where(Signal.status == signal_status)
    rows = db.execute(stmt.order_by(Signal.received_at.desc()).limit(limit))
    return [
        SignalOut.model_validate(signal).model_copy(update={"source_name": name})
        for signal, name in rows
    ]


@router.get("/signals/{signal_id}", response_model=SignalDetailOut)
def get_signal(db: DbSession, tenant_id: TenantId, signal_id: uuid.UUID) -> SignalDetailOut:
    signal = db.scalar(select(Signal).where(Signal.id == signal_id, Signal.tenant_id == tenant_id))
    if signal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "signal not found")
    order = db.scalar(
        select(Order).where(Order.tenant_id == tenant_id, Order.signal_id == signal_id)
    )
    entity_ids = [signal.id] + ([order.id] if order else [])
    events = db.scalars(
        select(TradeEvent)
        .where(TradeEvent.tenant_id == tenant_id, TradeEvent.entity_id.in_(entity_ids))
        .order_by(TradeEvent.created_at)
    )
    source_name = db.scalar(select(SignalSource.name).where(SignalSource.id == signal.source_id))
    return SignalDetailOut.model_validate(
        {
            **SignalOut.model_validate(signal).model_dump(),
            "source_name": source_name,
            "raw_text": signal.raw_text,
            "order": OrderOut.model_validate(order) if order else None,
            "events": [TradeEventOut.model_validate(e) for e in events],
        }
    )


@router.get("/orders", response_model=list[OrderOut])
def list_orders(db: DbSession, tenant_id: TenantId, limit: Limit = 50) -> list[Order]:
    stmt = (
        select(Order)
        .where(Order.tenant_id == tenant_id)
        .order_by(Order.created_at.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt))
