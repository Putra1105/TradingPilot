from decimal import Decimal

from app.domain.enums import OrderStatus, OrderType, Side
from app.exchange.base import OrderRequest
from app.exchange.paper import PaperExchangeAdapter


def _request(client_order_id: str = "tp-1", quantity: str = "0.5") -> OrderRequest:
    return OrderRequest(
        client_order_id=client_order_id,
        symbol="BTCUSDT",
        side=Side.LONG,
        order_type=OrderType.LIMIT,
        quantity=Decimal(quantity),
        price=Decimal("65000"),
        leverage=5,
        stop_loss=Decimal("64000"),
        take_profits=(Decimal("66000"),),
    )


def test_fills_at_limit_price() -> None:
    result = PaperExchangeAdapter(instant_fill=True).place_order(_request())
    assert result.status is OrderStatus.FILLED
    assert result.filled_quantity == Decimal("0.5")
    assert result.avg_fill_price == Decimal("65000")


def test_idempotent_on_client_order_id() -> None:
    adapter = PaperExchangeAdapter(instant_fill=True)
    first = adapter.place_order(_request())
    second = adapter.place_order(_request())
    assert first == second
    assert adapter.get_order("tp-1") == first


def test_rejects_zero_quantity() -> None:
    result = PaperExchangeAdapter(instant_fill=True).place_order(_request(quantity="0"))
    assert result.status is OrderStatus.REJECTED
