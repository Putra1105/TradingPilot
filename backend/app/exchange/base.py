from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.domain.enums import OrderStatus, OrderType, Side


class ExchangeError(Exception):
    """The exchange definitely did not accept the order."""


class ExchangeUnavailable(ExchangeError):
    """Outcome unknown (timeout, 5xx). Leave the order PENDING and reconcile, never re-guess."""


@dataclass(frozen=True, slots=True)
class OrderRequest:
    client_order_id: str
    symbol: str
    side: Side
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None
    leverage: int
    stop_loss: Decimal
    take_profits: tuple[Decimal, ...]


@dataclass(frozen=True, slots=True)
class OrderResult:
    client_order_id: str
    exchange_order_id: str
    status: OrderStatus
    filled_quantity: Decimal
    avg_fill_price: Decimal | None
    raw: dict[str, Any] = field(default_factory=dict)


class ExchangeAdapter(ABC):
    name: str
    is_live: bool
    # True: the entry limit is the edge of the signal's zone that the price meets first.
    # False: the middle of the zone.
    enters_at_zone_edge: bool = False

    @abstractmethod
    def place_order(self, request: OrderRequest) -> OrderResult:
        """Must be idempotent on client_order_id: a repeat returns the original order."""

    @abstractmethod
    def get_order(self, client_order_id: str) -> OrderResult | None: ...
