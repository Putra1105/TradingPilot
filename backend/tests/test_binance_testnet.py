"""Testnet adapter and exchange sync against an in-memory fake of Binance USD-M Futures."""

import itertools
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Order, Position, Tenant
from app.domain.enums import OrderStatus, OrderType, PositionStatus, Side
from app.exchange.base import ExchangeError, ExchangeUnavailable, OrderRequest
from app.exchange.binance_testnet import (
    BinanceLiveAdapter,
    BinanceTestnetAdapter,
    SymbolFilters,
    plan_take_profits,
    stop_loss_id,
    take_profit_id,
)
from app.exchange.factory import get_exchange_adapter
from app.exchange.market_data import MarketDataProvider
from app.services.exchange_sync import reconcile_entries, sync_positions
from app.services.execution import execute_signal
from app.services.ingestion import ingest_message
from app.services.positions import monitor_open_positions
from tests.helpers import CONTEXT, INGESTION_CONFIG, make_message

BASE = "https://demo-fapi.binance.com"
FILTERS = SymbolFilters(
    tick_size=Decimal("0.1"),
    step_size=Decimal("0.001"),
    min_qty=Decimal("0.001"),
    min_notional=Decimal("5"),
)


class FakeBinance:
    """Just enough of the USD-M Futures REST API for the adapter."""

    def __init__(self, *, fill_entries: bool = True) -> None:
        self.fill_entries = fill_entries
        self.orders: dict[str, dict[str, Any]] = {}  # by clientOrderId
        self.algos: dict[str, dict[str, Any]] = {}  # by clientAlgoId
        self.requests: list[tuple[str, str, dict[str, str], httpx.Headers]] = []
        self.unavailable = False
        self._ids = itertools.count(1000)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _json(self, body: Any, status: int = 200) -> httpx.Response:
        return httpx.Response(status, content=json.dumps(body))

    def _error(self, code: int, msg: str) -> httpx.Response:
        return self._json({"code": code, "msg": msg}, 400)

    def handle(self, request: httpx.Request) -> httpx.Response:
        params = dict(parse_qsl(request.url.query.decode()))
        key = (request.method, request.url.path)
        self.requests.append((request.method, request.url.path, params, request.headers))
        if self.unavailable:
            return httpx.Response(503)
        if key == ("GET", "/fapi/v1/exchangeInfo"):
            return self._json(
                {
                    "symbols": [
                        {
                            "symbol": "BTCUSDT",
                            "filters": [
                                {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                                {"filterType": "MIN_NOTIONAL", "notional": "5"},
                            ],
                        }
                    ]
                }
            )
        if key == ("POST", "/fapi/v1/marginType"):
            return self._error(-4046, "No need to change margin type.")
        if key == ("POST", "/fapi/v1/leverage"):
            return self._json({"leverage": int(params["leverage"]), "symbol": params["symbol"]})
        if key == ("POST", "/fapi/v1/order"):
            cid = params["newClientOrderId"]
            if cid in self.orders:
                return self._error(-4116, "clientOrderId is duplicated")
            filled = self.fill_entries
            self.orders[cid] = {
                "orderId": next(self._ids),
                "clientOrderId": cid,
                "symbol": params["symbol"],
                "status": "FILLED" if filled else "NEW",
                "origQty": params["quantity"],
                "executedQty": params["quantity"] if filled else "0",
                "avgPrice": params["price"] if filled else "0",
                "price": params["price"],
            }
            return self._json(self.orders[cid])
        if key == ("GET", "/fapi/v1/order"):
            order = self._find_order(params)
            return self._json(order) if order else self._error(-2013, "Order does not exist.")
        if key == ("DELETE", "/fapi/v1/order"):
            order = self._find_order(params)
            if not order:
                return self._error(-2013, "Order does not exist.")
            order["status"] = "CANCELED"
            return self._json(order)
        if key == ("POST", "/fapi/v1/algoOrder"):
            cid = params["clientAlgoId"]
            self.algos[cid] = {**params, "algoId": next(self._ids), "algoStatus": "NEW"}
            return self._json(self.algos[cid])
        if key == ("GET", "/fapi/v1/algoOrder"):
            algo = self.algos.get(params["clientAlgoId"])
            if algo is None:
                return self._error(-2013, "Order does not exist.")
            return self._json({**algo, "actualOrderId": algo.get("actualOrderId", "")})
        if key == ("DELETE", "/fapi/v1/algoOrder"):
            algo = self.algos.get(params["clientAlgoId"])
            if algo is None or algo["algoStatus"] != "NEW":
                return self._error(-2011, "Unknown order sent.")
            algo["algoStatus"] = "CANCELED"
            return self._json({"code": "200", "msg": "success"})
        return httpx.Response(404)

    def _find_order(self, params: dict[str, str]) -> dict[str, Any] | None:
        if "origClientOrderId" in params:
            return self.orders.get(params["origClientOrderId"])
        for order in self.orders.values():
            if str(order["orderId"]) == params.get("orderId"):
                return order
        return None

    # -- test controls --
    def fill_entry(self, cid: str, quantity: str | None = None) -> None:
        order = self.orders[cid]
        order["executedQty"] = quantity or order["origQty"]
        order["avgPrice"] = order["price"]
        order["status"] = "FILLED" if quantity is None else "PARTIALLY_FILLED"

    def trigger(self, client_algo_id: str, price: str, quantity: str) -> None:
        algo = self.algos[client_algo_id]
        order_id = next(self._ids)
        algo["algoStatus"] = "FINISHED"
        algo["actualOrderId"] = str(order_id)
        self.orders[f"algo-{order_id}"] = {
            "orderId": order_id,
            "symbol": algo["symbol"],
            "status": "FILLED",
            "executedQty": quantity,
            "avgPrice": price,
        }

    def posted(self, path: str) -> list[dict[str, str]]:
        return [p for m, pth, p, _ in self.requests if m == "POST" and pth == path]


def _adapter(fake: FakeBinance) -> BinanceTestnetAdapter:
    client = httpx.Client(base_url=BASE, transport=fake.transport())
    return BinanceTestnetAdapter("test-key", "test-secret", BASE, client=client)


def _request(**overrides: Any) -> OrderRequest:
    values: dict[str, Any] = {
        "client_order_id": "tp-" + "a" * 32,
        "symbol": "BTCUSDT",
        "side": Side.LONG,
        "order_type": OrderType.LIMIT,
        "quantity": Decimal("0.0809"),
        "price": Decimal("65250.07"),
        "leverage": 10,
        "stop_loss": Decimal("64000"),
        "take_profits": (Decimal("66000"), Decimal("67000")),
    }
    values.update(overrides)
    return OrderRequest(**values)


# ---- safety -------------------------------------------------------------------------


def test_testnet_mode_needs_keys() -> None:
    with pytest.raises(ValidationError, match="BINANCE_TESTNET_API_KEY"):
        Settings(_env_file=None, execution_mode="TESTNET")


def test_testnet_mode_refuses_mainnet_host() -> None:
    with pytest.raises(ValidationError, match="testnet host"):
        Settings(
            _env_file=None,
            execution_mode="TESTNET",
            binance_testnet_base_url="https://fapi.binance.com",
            binance_testnet_api_key="k",
            binance_testnet_api_secret="s",
        )


def test_testnet_keys_still_need_a_testnet_host() -> None:
    with pytest.raises(ValidationError, match="testnet host"):
        Settings(
            _env_file=None,
            binance_testnet_base_url="https://fapi.binance.com",
            binance_testnet_api_key="k",
            binance_testnet_api_secret="s",
        )


def test_factory_builds_testnet_adapter() -> None:
    settings = Settings(
        _env_file=None,
        execution_mode="TESTNET",
        binance_testnet_api_key="k",
        binance_testnet_api_secret="s",
    )
    adapter = get_exchange_adapter(settings)
    assert isinstance(adapter, BinanceTestnetAdapter)
    assert adapter.is_live is False
    adapter.close()


@pytest.mark.parametrize(
    "url", ["https://fapi.binance.com", "http://demo-fapi.binance.com", "https://evil.example"]
)
def test_adapter_refuses_non_testnet_host(url: str) -> None:
    with pytest.raises(ExchangeError, match="refusing Binance host"):
        BinanceTestnetAdapter("k", "s", url)


@pytest.mark.parametrize(
    "url",
    ["https://demo-fapi.binance.com", "http://fapi.binance.com", "https://evil.example"],
)
def test_live_adapter_refuses_other_hosts(url: str) -> None:
    with pytest.raises(ExchangeError, match="refusing Binance host"):
        BinanceLiveAdapter("k", "s", url)


def test_live_adapter_is_live_on_mainnet() -> None:
    adapter = BinanceLiveAdapter("k", "s")
    assert adapter.is_live is True and adapter.name == "binance-live"
    adapter.close()


# ---- entry orders -------------------------------------------------------------------


def test_place_order_rounds_signs_and_sets_isolated_leverage() -> None:
    fake = FakeBinance()
    result = _adapter(fake).place_order(_request())

    assert result.status == OrderStatus.FILLED
    assert result.filled_quantity == Decimal("0.08")
    assert result.avg_fill_price == Decimal("65250")
    [order] = fake.posted("/fapi/v1/order")
    # LONG limit price rounded down to the tick, quantity down to the step.
    assert order["price"] == "65250"
    assert order["quantity"] == "0.08"
    assert order["type"] == "LIMIT" and order["timeInForce"] == "GTC"
    assert order["newClientOrderId"] == "tp-" + "a" * 32
    assert fake.posted("/fapi/v1/marginType") == [
        {**fake.posted("/fapi/v1/marginType")[0], "marginType": "ISOLATED"}
    ]
    assert fake.posted("/fapi/v1/leverage")[0]["leverage"] == "10"
    signed = [(p, h) for m, path, p, h in fake.requests if path != "/fapi/v1/exchangeInfo"]
    assert all("signature" in p and h["X-MBX-APIKEY"] == "test-key" for p, h in signed)


def test_short_limit_price_rounds_up() -> None:
    fake = FakeBinance()
    _adapter(fake).place_order(_request(side=Side.SHORT, price=Decimal("65250.01")))
    assert fake.posted("/fapi/v1/order")[0]["price"] == "65250.1"


def test_place_order_is_idempotent() -> None:
    fake = FakeBinance()
    adapter = _adapter(fake)
    first = adapter.place_order(_request())
    second = adapter.place_order(_request())
    assert second.exchange_order_id == first.exchange_order_id
    assert len(fake.posted("/fapi/v1/order")) == 1


def test_quantity_below_minimum_is_rejected_without_an_order() -> None:
    fake = FakeBinance()
    result = _adapter(fake).place_order(_request(quantity=Decimal("0.0004")))
    assert result.status == OrderStatus.REJECTED
    assert "below minimum" in result.raw["reason"]
    assert fake.posted("/fapi/v1/order") == []


def test_server_error_means_outcome_unknown() -> None:
    fake = FakeBinance()
    fake.unavailable = True
    with pytest.raises(ExchangeUnavailable):
        _adapter(fake).place_order(_request())


def test_take_profit_plan_splits_and_drops_targets_too_small() -> None:
    targets = (Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4"))
    assert plan_take_profits(Decimal("0.010"), targets, FILTERS) == [
        (Decimal("1"), Decimal("0.002")),
        (Decimal("2"), Decimal("0.002")),
        (Decimal("3"), Decimal("0.002")),
        (Decimal("4"), Decimal("0.004")),
    ]
    # 0.003 cannot make four shares of at least 0.001: three targets are used.
    assert [q for _, q in plan_take_profits(Decimal("0.003"), targets, FILTERS)] == [
        Decimal("0.001")
    ] * 3


# ---- full flow with the database --------------------------------------------------


def _signal(session: Session, tenant: Tenant) -> uuid.UUID:
    result = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    session.commit()
    assert result.signal_id is not None
    return result.signal_id


def _execute(session: Session, tenant: Tenant, adapter: BinanceTestnetAdapter) -> Order:
    order = execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=_signal(session, tenant),
        adapter=adapter,
        context=replace(CONTEXT),
    )
    assert order is not None
    return order


def _position(session: Session) -> Position:
    """Read the position and end the read transaction (the test DB has one connection)."""
    session.expire_all()
    position = session.scalar(select(Position))
    assert position is not None
    session.expunge(position)
    session.rollback()
    return position


def _order_status(session: Session, order_id: uuid.UUID) -> str:
    session.expire_all()
    status = session.get(Order, order_id).status
    session.rollback()
    return status


def test_filled_entry_gets_stop_loss_and_take_profits(
    session: Session, session_factory: sessionmaker[Session], tenant: Tenant
) -> None:
    fake = FakeBinance()
    adapter = _adapter(fake)
    order = _execute(session, tenant, adapter)
    assert order.exchange == "binance-testnet"
    assert order.status == OrderStatus.FILLED

    sync_positions(session_factory, adapter)
    cid = order.client_order_id
    sl = fake.algos[stop_loss_id(cid)]
    assert (sl["type"], sl["side"], sl["closePosition"]) == ("STOP_MARKET", "SELL", "true")
    assert sl["algoType"] == "CONDITIONAL" and sl["triggerPrice"] == "64000"
    tps = [fake.algos[take_profit_id(cid, i)] for i in range(2)]
    assert [tp["triggerPrice"] for tp in tps] == ["66000", "67000"]
    assert [tp["quantity"] for tp in tps] == ["0.04", "0.04"]
    assert all(tp["reduceOnly"] == "true" and tp["type"] == "TAKE_PROFIT_MARKET" for tp in tps)

    # A second pass places nothing new.
    sync_positions(session_factory, adapter)
    assert len(fake.posted("/fapi/v1/algoOrder")) == 3


def test_exchange_fills_close_the_position_and_cancel_the_rest(
    session: Session, session_factory: sessionmaker[Session], tenant: Tenant
) -> None:
    fake = FakeBinance()
    adapter = _adapter(fake)
    order = _execute(session, tenant, adapter)
    cid = order.client_order_id
    sync_positions(session_factory, adapter)

    fake.trigger(take_profit_id(cid, 0), price="66010", quantity="0.04")
    assert sync_positions(session_factory, adapter) == 1
    position = _position(session)
    assert position.status == PositionStatus.OPEN
    assert position.take_profits_hit == 1
    assert position.remaining_quantity == Decimal("0.04")
    assert position.realized_pnl == (Decimal("66010") - position.entry_price) * Decimal("0.04")

    fake.trigger(stop_loss_id(cid), price="63990", quantity="0.04")
    assert sync_positions(session_factory, adapter) == 1
    position = _position(session)
    assert position.status == PositionStatus.CLOSED
    assert position.close_reason == "STOP_LOSS"
    assert fake.algos[take_profit_id(cid, 1)]["algoStatus"] == "CANCELED"


def test_resting_entry_opens_position_when_filled(
    session: Session, session_factory: sessionmaker[Session], tenant: Tenant
) -> None:
    fake = FakeBinance(fill_entries=False)
    adapter = _adapter(fake)
    order = _execute(session, tenant, adapter)
    order_id, cid = order.id, order.client_order_id
    assert order.status == OrderStatus.SUBMITTED
    assert session.scalar(select(Position)) is None
    session.rollback()

    assert reconcile_entries(session_factory, adapter, timedelta(hours=1)) == 0
    fake.fill_entry(cid)
    assert reconcile_entries(session_factory, adapter, timedelta(hours=1)) == 1
    assert _order_status(session, order_id) == OrderStatus.FILLED
    assert _position(session).quantity == Decimal("0.08")


def test_entry_not_filled_in_time_is_cancelled(
    session: Session, session_factory: sessionmaker[Session], tenant: Tenant
) -> None:
    fake = FakeBinance(fill_entries=False)
    adapter = _adapter(fake)
    order = _execute(session, tenant, adapter)
    fake.fill_entry(order.client_order_id, quantity="0.02")  # partly filled

    later = datetime.now(UTC) + timedelta(hours=2)
    reconcile_entries(session_factory, adapter, timedelta(hours=1), now=later)
    assert _order_status(session, order.id) == OrderStatus.CANCELLED
    assert fake.orders[order.client_order_id]["status"] == "CANCELED"
    # The filled part still becomes a position, so it gets protected.
    assert _position(session).quantity == Decimal("0.02")


class _FixedPrice(MarketDataProvider):
    def mark_prices(self, symbols: set[str]) -> dict[str, Decimal]:
        return {s: Decimal("50000") for s in symbols}


def test_monitor_does_not_simulate_testnet_positions(
    session: Session, session_factory: sessionmaker[Session], tenant: Tenant
) -> None:
    _execute(session, tenant, _adapter(FakeBinance()))
    # Far below the stop: a paper position would be closed here.
    assert monitor_open_positions(session_factory, _FixedPrice()) == 0
    position = _position(session)
    assert position.status == PositionStatus.OPEN
    assert position.last_mark_price == Decimal("50000")
