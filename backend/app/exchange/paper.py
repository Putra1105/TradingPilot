import uuid

from app.domain.enums import OrderStatus
from app.exchange.base import ExchangeAdapter, OrderRequest, OrderResult


class PaperExchangeAdapter(ExchangeAdapter):
    """Simulated Binance USD-M Futures.

    An entry is accepted and waits (SUBMITTED). The position monitor fills it once the real
    market price reaches it (services/paper_entries.py, ADR 0010). State is in memory; the
    database is the durable record.

    instant_fill=True fills at the limit price at once. For tests only: it opens trades at
    prices the market may never have traded at.
    """

    name = "paper"
    is_live = False

    def __init__(self, *, instant_fill: bool = False) -> None:
        self.instant_fill = instant_fill
        self.enters_at_zone_edge = not instant_fill
        self._orders: dict[str, OrderResult] = {}

    def place_order(self, request: OrderRequest) -> OrderResult:
        if existing := self._orders.get(request.client_order_id):
            return existing

        if request.quantity <= 0 or request.price is None or request.price <= 0:
            result = OrderResult(
                client_order_id=request.client_order_id,
                exchange_order_id=f"paper-{uuid.uuid4().hex[:16]}",
                status=OrderStatus.REJECTED,
                filled_quantity=0 * request.quantity,
                avg_fill_price=None,
                raw={"reason": "invalid quantity or price"},
            )
        elif not self.instant_fill:
            result = OrderResult(
                client_order_id=request.client_order_id,
                exchange_order_id=f"paper-{uuid.uuid4().hex[:16]}",
                status=OrderStatus.SUBMITTED,
                filled_quantity=0 * request.quantity,
                avg_fill_price=None,
                raw={"fill_model": "mark_price", "limit_price": str(request.price)},
            )
        else:
            result = OrderResult(
                client_order_id=request.client_order_id,
                exchange_order_id=f"paper-{uuid.uuid4().hex[:16]}",
                status=OrderStatus.FILLED,
                filled_quantity=request.quantity,
                avg_fill_price=request.price,
                raw={"fill_model": "instant_at_limit"},
            )
        self._orders[request.client_order_id] = result
        return result

    def get_order(self, client_order_id: str) -> OrderResult | None:
        return self._orders.get(client_order_id)
