import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.schemas.types import Money


class _ReadModel(BaseModel):
    # Decimals serialise as JSON strings so no precision is lost in transit.
    model_config = ConfigDict(from_attributes=True)


class SignalOut(_ReadModel):
    id: uuid.UUID
    source_id: uuid.UUID
    source_name: str | None = None
    external_message_id: str
    status: str
    reject_code: str | None
    reject_detail: str | None
    symbol: str | None
    side: str | None
    entry_low: Money | None
    entry_high: Money | None
    stop_loss: Money | None
    stop_loss_is_default: bool = False
    take_profits: list[Money] | None
    leverage: int | None
    received_at: datetime
    created_at: datetime


class TradeEventOut(_ReadModel):
    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    from_state: str | None
    to_state: str
    payload: dict[str, Any] | None
    created_at: datetime


class OrderOut(_ReadModel):
    id: uuid.UUID
    signal_id: uuid.UUID
    client_order_id: str
    exchange: str
    is_paper: bool
    symbol: str
    side: str
    order_type: str
    quantity: Money
    price: Money | None
    leverage: int
    stop_loss: Money
    take_profits: list[Money]
    status: str
    exchange_order_id: str | None
    filled_quantity: Money
    avg_fill_price: Money | None
    created_at: datetime


class SignalDetailOut(SignalOut):
    raw_text: str
    order: OrderOut | None
    events: list[TradeEventOut]
