import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict


class _ReadModel(BaseModel):
    # Decimals serialise as JSON strings so no precision is lost in transit.
    model_config = ConfigDict(from_attributes=True)


class SignalOut(_ReadModel):
    id: uuid.UUID
    source_id: uuid.UUID
    external_message_id: str
    status: str
    reject_code: str | None
    reject_detail: str | None
    symbol: str | None
    side: str | None
    entry_low: Decimal | None
    entry_high: Decimal | None
    stop_loss: Decimal | None
    take_profits: list[Decimal] | None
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
    quantity: Decimal
    price: Decimal | None
    leverage: int
    stop_loss: Decimal
    take_profits: list[Decimal]
    status: str
    exchange_order_id: str | None
    filled_quantity: Decimal
    avg_fill_price: Decimal | None
    created_at: datetime


class SignalDetailOut(SignalOut):
    raw_text: str
    order: OrderOut | None
    events: list[TradeEventOut]
