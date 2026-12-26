"""Binance USD-M Futures adapters: TESTNET (fake funds) and REAL (real money).

Safety: each adapter only talks to its own hosts (BinanceTestnetAdapter: the testnet hosts,
BinanceLiveAdapter: fapi.binance.com) and only to the endpoints in ENDPOINTS. The REAL
adapter is built only by services/trading_mode.py, after the checks of ADR 0008.

Order flow for one signal (see docs/adr/0007-binance-testnet-execution.md):
1. Entry: ISOLATED margin, the signal's leverage, a GTC LIMIT order whose client id is the
   signal's deterministic client_order_id. A repeat call finds the order and returns it.
2. Protection, once the entry has filled: one STOP_MARKET (closePosition) for the stop
   loss and one reduce-only TAKE_PROFIT_MARKET per target. Binance only accepts these
   conditional types through the Algo Order API (/fapi/v1/algoOrder, since 2025-12-09).
   Each has a deterministic clientAlgoId, so placing them again is safe.
3. Fills of the protective orders are read back by the exchange sync (services) and turned
   into position fills at the real executed price and quantity.
"""

import hashlib
import hmac
import logging
import time
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from app.core.config import LIVE_BASE_URL, LIVE_HOSTS, TESTNET_HOSTS
from app.domain.enums import OrderStatus, Side
from app.exchange.base import (
    ExchangeAdapter,
    ExchangeError,
    ExchangeUnavailable,
    OrderRequest,
    OrderResult,
)

logger = logging.getLogger(__name__)

RECV_WINDOW_MS = 10_000

# (method, path) -> signed. Anything else is refused before a request is built.
ENDPOINTS: dict[tuple[str, str], bool] = {
    ("GET", "/fapi/v1/exchangeInfo"): False,
    ("GET", "/fapi/v1/order"): True,
    ("POST", "/fapi/v1/order"): True,
    ("DELETE", "/fapi/v1/order"): True,
    ("POST", "/fapi/v1/leverage"): True,
    ("POST", "/fapi/v1/marginType"): True,
    ("GET", "/fapi/v1/algoOrder"): True,
    ("POST", "/fapi/v1/algoOrder"): True,
    ("DELETE", "/fapi/v1/algoOrder"): True,
}

NO_SUCH_ORDER = -2013
NO_NEED_TO_CHANGE_MARGIN_TYPE = -4046

_ORDER_STATUS = {
    "NEW": OrderStatus.SUBMITTED,
    "PARTIALLY_FILLED": OrderStatus.PARTIALLY_FILLED,
    "FILLED": OrderStatus.FILLED,
    "CANCELED": OrderStatus.CANCELLED,
    "EXPIRED": OrderStatus.CANCELLED,
    "EXPIRED_IN_MATCH": OrderStatus.CANCELLED,
    "REJECTED": OrderStatus.REJECTED,
}


class BinanceRequestError(ExchangeError):
    """Binance answered 4xx: the request was definitely not accepted."""

    def __init__(self, message: str, code: int | None, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class SymbolFilters:
    tick_size: Decimal
    step_size: Decimal
    min_qty: Decimal
    min_notional: Decimal


@dataclass(frozen=True, slots=True)
class ProtectiveOrder:
    client_algo_id: str
    triggered: bool
    # Filled quantity and average price of the order the trigger created (0 / None if none).
    executed_qty: Decimal
    avg_price: Decimal | None
    status: str


def _dec(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ExchangeError(f"unexpected number from Binance: {value!r}") from exc


def round_to_step(value: Decimal, step: Decimal, rounding: str = ROUND_DOWN) -> Decimal:
    if step <= 0:
        return value
    return ((value / step).to_integral_value(rounding=rounding) * step).normalize()


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def stop_loss_id(client_order_id: str) -> str:
    # client ids are at most 36 chars; the entry id is "tp-" + 32 hex = 35.
    return f"{client_order_id[:32]}-sl"


def take_profit_id(client_order_id: str, index: int) -> str:
    return f"{client_order_id[:32]}-t{index + 1}"


def plan_take_profits(
    quantity: Decimal, take_profits: tuple[Decimal, ...], filters: SymbolFilters
) -> list[tuple[Decimal, Decimal]]:
    """(target, quantity) per take-profit order: equal shares, the last takes the remainder.

    When a share would be below the exchange minimum, fewer (the first) targets are used, so
    a small position still gets a take profit instead of an order Binance rejects.
    """
    for count in range(len(take_profits), 0, -1):
        share = round_to_step(quantity / count, filters.step_size)
        if share >= filters.min_qty and share > 0:
            shares = [share] * (count - 1) + [quantity - share * (count - 1)]
            return list(zip(take_profits[:count], shares, strict=True))
    return []


def _close_side(side: Side) -> str:
    return "SELL" if side is Side.LONG else "BUY"


def close_id(client_order_id: str) -> str:
    """Client id of the market order that closes a position by hand (emergency stop)."""
    return f"{client_order_id[:32]}-x"


def stepped_stop_id(client_order_id: str, level: int) -> str:
    """Client id of the stop at a level: 0 the original, 1 the entry, 2 TP1, 3 TP2, ..."""
    if level == 0:
        return stop_loss_id(client_order_id)
    return f"{client_order_id[:32]}-be" if level == 1 else f"{client_order_id[:32]}-s{level}"


class BinanceTestnetAdapter(ExchangeAdapter):
    name = "binance-testnet"
    is_live = False
    allowed_hosts: frozenset[str] = TESTNET_HOSTS

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = "https://demo-fapi.binance.com",
        client: httpx.Client | None = None,
    ) -> None:
        # Second, independent guard (Settings checks the same): this adapter's hosts only.
        url = urlparse(base_url)
        if url.scheme != "https" or url.hostname not in self.allowed_hosts:
            raise ExchangeError(f"refusing Binance host {base_url} for {self.name}")
        if not api_key or not api_secret:
            raise ExchangeError("Binance API key and secret are required")
        self._api_key = api_key
        self._secret = api_secret.encode()
        self._client = client or httpx.Client(base_url=base_url, timeout=10.0)
        self._filters: dict[str, SymbolFilters] = {}

    # ---- HTTP ---------------------------------------------------------------

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, params: dict[str, Any] | None = None) -> Any:
        if (method, path) not in ENDPOINTS:
            raise ExchangeError(f"endpoint not allowed: {method} {path}")
        signed = ENDPOINTS[(method, path)]
        query = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if signed:
            query["timestamp"] = int(time.time() * 1000)
            query["recvWindow"] = RECV_WINDOW_MS
            payload = urlencode(query)
            query_string = f"{payload}&signature={self._sign(payload)}"
            headers["X-MBX-APIKEY"] = self._api_key
        else:
            query_string = urlencode(query)
        url = f"{path}?{query_string}" if query_string else path
        try:
            response = self._client.request(method, url, headers=headers)
        except httpx.TimeoutException as exc:
            raise ExchangeUnavailable(f"{method} {path}: timeout") from exc
        except httpx.TransportError as exc:
            raise ExchangeUnavailable(f"{method} {path}: {exc}") from exc
        if response.status_code >= 500 or response.status_code in (408, 429, 418):
            raise ExchangeUnavailable(f"{method} {path}: HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise ExchangeUnavailable(f"{method} {path}: response is not JSON") from exc
        if response.status_code >= 400:
            code = body.get("code") if isinstance(body, dict) else None
            msg = body.get("msg") if isinstance(body, dict) else response.text[:200]
            raise BinanceRequestError(f"{method} {path}: {code} {msg}", code, response.status_code)
        return body

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    # ---- exchange info --------------------------------------------------------

    def filters(self, symbol: str) -> SymbolFilters:
        if symbol in self._filters:
            return self._filters[symbol]
        info = self._request("GET", "/fapi/v1/exchangeInfo")
        for item in info.get("symbols", []):
            by_type = {f.get("filterType"): f for f in item.get("filters", [])}
            try:
                self._filters[item["symbol"]] = SymbolFilters(
                    tick_size=_dec(by_type["PRICE_FILTER"]["tickSize"]),
                    step_size=_dec(by_type["LOT_SIZE"]["stepSize"]),
                    min_qty=_dec(by_type["LOT_SIZE"]["minQty"]),
                    min_notional=_dec(by_type.get("MIN_NOTIONAL", {}).get("notional", "0")),
                )
            except (KeyError, ExchangeError):
                continue
        if symbol not in self._filters:
            raise ExchangeError(f"{symbol} is not tradeable on {self.name}")
        return self._filters[symbol]

    # ---- entry ----------------------------------------------------------------

    def _result(self, client_order_id: str, data: dict[str, Any]) -> OrderResult:
        status = _ORDER_STATUS.get(str(data.get("status")), OrderStatus.SUBMITTED)
        executed = _dec(data.get("executedQty", "0"))
        avg = _dec(data.get("avgPrice", "0"))
        return OrderResult(
            client_order_id=client_order_id,
            exchange_order_id=str(data.get("orderId", "")),
            status=status,
            filled_quantity=executed,
            avg_fill_price=avg if avg > 0 else None,
            raw={"exchange": self.name, "binance_status": data.get("status")},
        )

    def get_order(self, client_order_id: str, symbol: str | None = None) -> OrderResult | None:
        if symbol is None:
            raise ExchangeError("Binance needs the symbol to look up an order")
        try:
            data = self._request(
                "GET", "/fapi/v1/order", {"symbol": symbol, "origClientOrderId": client_order_id}
            )
        except BinanceRequestError as exc:
            if exc.code == NO_SUCH_ORDER:
                return None
            raise
        return self._result(client_order_id, data)

    def cancel_order(self, client_order_id: str, symbol: str) -> None:
        try:
            self._request(
                "DELETE", "/fapi/v1/order", {"symbol": symbol, "origClientOrderId": client_order_id}
            )
        except BinanceRequestError as exc:
            if exc.code != NO_SUCH_ORDER:
                raise

    def _rejected(self, request: OrderRequest, reason: str) -> OrderResult:
        return OrderResult(
            client_order_id=request.client_order_id,
            exchange_order_id="not-sent",
            status=OrderStatus.REJECTED,
            filled_quantity=Decimal(0),
            avg_fill_price=None,
            raw={"exchange": self.name, "reason": reason},
        )

    def place_order(self, request: OrderRequest) -> OrderResult:
        if existing := self.get_order(request.client_order_id, request.symbol):
            return existing
        if request.price is None or request.price <= 0 or request.quantity <= 0:
            return self._rejected(request, "invalid quantity or price")

        filters = self.filters(request.symbol)
        # Round the limit price in the trader's favour and the quantity down.
        rounding = ROUND_DOWN if request.side is Side.LONG else ROUND_CEILING
        price = round_to_step(request.price, filters.tick_size, rounding)
        quantity = round_to_step(request.quantity, filters.step_size)
        if quantity < filters.min_qty or quantity <= 0:
            return self._rejected(request, f"quantity {quantity} below minimum {filters.min_qty}")
        if price * quantity < filters.min_notional:
            return self._rejected(
                request, f"notional {price * quantity} below minimum {filters.min_notional}"
            )

        try:
            self._request(
                "POST",
                "/fapi/v1/marginType",
                {"symbol": request.symbol, "marginType": "ISOLATED"},
            )
        except BinanceRequestError as exc:
            if exc.code != NO_NEED_TO_CHANGE_MARGIN_TYPE:
                raise
        self._request(
            "POST", "/fapi/v1/leverage", {"symbol": request.symbol, "leverage": request.leverage}
        )
        data = self._request(
            "POST",
            "/fapi/v1/order",
            {
                "symbol": request.symbol,
                "side": "BUY" if request.side is Side.LONG else "SELL",
                "type": "LIMIT",
                "timeInForce": "GTC",
                "quantity": _plain(quantity),
                "price": _plain(price),
                "newClientOrderId": request.client_order_id,
                "newOrderRespType": "RESULT",
            },
        )
        return self._result(request.client_order_id, data)

    # ---- protection (Algo Order API) -------------------------------------------

    def get_protective(self, client_algo_id: str, symbol: str) -> ProtectiveOrder | None:
        try:
            data = self._request("GET", "/fapi/v1/algoOrder", {"clientAlgoId": client_algo_id})
        except BinanceRequestError as exc:
            if exc.status == 400 and exc.code in (NO_SUCH_ORDER, -2011):
                return None
            raise
        actual_id = str(data.get("actualOrderId") or "")
        executed = Decimal(0)
        avg: Decimal | None = None
        if actual_id:
            # The trigger created a real order: read its fills from the order itself.
            order = self._request("GET", "/fapi/v1/order", {"symbol": symbol, "orderId": actual_id})
            executed = _dec(order.get("executedQty", "0"))
            price = _dec(order.get("avgPrice", "0"))
            avg = price if price > 0 else None
        return ProtectiveOrder(
            client_algo_id=client_algo_id,
            triggered=bool(actual_id),
            executed_qty=executed,
            avg_price=avg,
            status=str(data.get("algoStatus", "")),
        )

    def place_stop_loss(
        self,
        client_order_id: str,
        symbol: str,
        side: Side,
        stop_loss: Decimal,
        algo_id: str | None = None,
    ) -> None:
        filters = self.filters(symbol)
        self._request(
            "POST",
            "/fapi/v1/algoOrder",
            {
                "algoType": "CONDITIONAL",
                "symbol": symbol,
                "side": _close_side(side),
                "type": "STOP_MARKET",
                "triggerPrice": _plain(round_to_step(stop_loss, filters.tick_size, ROUND_HALF_UP)),
                "closePosition": "true",
                "workingType": "MARK_PRICE",
                "priceProtect": "true",
                "clientAlgoId": algo_id or stop_loss_id(client_order_id),
            },
        )

    def place_take_profit(
        self,
        client_order_id: str,
        index: int,
        symbol: str,
        side: Side,
        target: Decimal,
        quantity: Decimal,
    ) -> None:
        filters = self.filters(symbol)
        self._request(
            "POST",
            "/fapi/v1/algoOrder",
            {
                "algoType": "CONDITIONAL",
                "symbol": symbol,
                "side": _close_side(side),
                "type": "TAKE_PROFIT_MARKET",
                "triggerPrice": _plain(round_to_step(target, filters.tick_size, ROUND_HALF_UP)),
                "quantity": _plain(quantity),
                "reduceOnly": "true",
                "workingType": "MARK_PRICE",
                "clientAlgoId": take_profit_id(client_order_id, index),
            },
        )

    def cancel_protective(self, client_algo_id: str) -> None:
        try:
            self._request("DELETE", "/fapi/v1/algoOrder", {"clientAlgoId": client_algo_id})
        except BinanceRequestError as exc:
            # Already triggered, cancelled or never placed: nothing left to cancel.
            logger.info("cancel %s: %s", client_algo_id, exc)

    # ---- manual close (emergency stop) -----------------------------------------------

    def close_position_market(
        self, client_order_id: str, symbol: str, side: Side, quantity: Decimal
    ) -> OrderResult | None:
        """Close what is left of a position with one reduce-only MARKET order.

        Idempotent: the order has a fixed client id and is looked up first. Returns None when
        the quantity rounds to nothing.
        """
        cid = close_id(client_order_id)
        if existing := self.get_order(cid, symbol):
            return existing
        filters = self.filters(symbol)
        qty = round_to_step(quantity, filters.step_size)
        if qty <= 0:
            return None
        data = self._request(
            "POST",
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": _close_side(side),
                "type": "MARKET",
                "quantity": _plain(qty),
                "reduceOnly": "true",
                "newClientOrderId": cid,
                "newOrderRespType": "RESULT",
            },
        )
        return self._result(cid, data)


class BinanceLiveAdapter(BinanceTestnetAdapter):
    """REAL money: the same order flow on fapi.binance.com. See ADR 0008."""

    name = "binance-live"
    is_live = True
    allowed_hosts = LIVE_HOSTS

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = LIVE_BASE_URL,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(api_key, api_secret, base_url=base_url, client=client)
