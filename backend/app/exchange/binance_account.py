"""Read-only access to a Binance account with the user's API key.

Only signed GET requests to the endpoints in READ_ONLY_ENDPOINTS can be made: balances,
open positions and the key's own restrictions. There is no code path here that places,
changes or cancels an order or moves funds. Live order execution would be a separate,
explicitly approved adapter (see docs/adr/0006-exchange-and-telegram-connections.md).
"""

import hashlib
import hmac
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

import httpx

logger = logging.getLogger(__name__)

FUTURES_URL = "https://fapi.binance.com"
SPOT_URL = "https://api.binance.com"

# (base url, path). Anything else is refused before a request is built.
READ_ONLY_ENDPOINTS = frozenset(
    {
        (FUTURES_URL, "/fapi/v1/time"),
        (FUTURES_URL, "/fapi/v3/account"),
        (FUTURES_URL, "/fapi/v2/positionRisk"),
        (SPOT_URL, "/sapi/v1/account/apiRestrictions"),
    }
)

RECV_WINDOW_MS = 10_000

# Binance error codes worth explaining to the user (in the dashboard's language).
_ERROR_HINTS = {
    -2014: "Format API key salah.",
    -2015: (
        "API key ditolak: key salah, IP server tidak masuk whitelist, atau izin "
        "Futures/Reading belum aktif."
    ),
    -1022: "Tanda tangan tidak valid: API secret salah.",
    -1021: "Jam server tidak sinkron dengan Binance.",
    -2008: "API key tidak dikenal.",
}


class BinanceApiError(Exception):
    def __init__(self, message: str, code: int | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status

    @property
    def friendly(self) -> str:
        if self.code in _ERROR_HINTS:
            return _ERROR_HINTS[self.code]
        if self.status == 451 or self.status == 403:
            return "Binance menolak akses dari lokasi/IP server ini."
        return f"Binance error: {self}"


def _dec(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)


@dataclass(frozen=True)
class KeyPermissions:
    reading: bool
    futures: bool
    spot_trading: bool
    withdrawals: bool
    ip_restricted: bool

    def as_dict(self) -> dict[str, bool]:
        return {
            "reading": self.reading,
            "futures": self.futures,
            "spot_trading": self.spot_trading,
            "withdrawals": self.withdrawals,
            "ip_restricted": self.ip_restricted,
        }


@dataclass(frozen=True)
class AssetBalance:
    asset: str
    wallet_balance: Decimal
    unrealized_pnl: Decimal
    margin_balance: Decimal
    available_balance: Decimal


@dataclass(frozen=True)
class LivePosition:
    symbol: str
    side: str
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    leverage: int
    liquidation_price: Decimal
    margin_type: str


@dataclass(frozen=True)
class FuturesAccount:
    wallet_balance: Decimal
    unrealized_pnl: Decimal
    margin_balance: Decimal
    available_balance: Decimal
    assets: list[AssetBalance] = field(default_factory=list)
    positions: list[LivePosition] = field(default_factory=list)


class BinanceAccountClient:
    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        futures: httpx.Client | None = None,
        spot: httpx.Client | None = None,
    ) -> None:
        self._key = api_key
        self._secret = api_secret.encode()
        self._clients = {
            FUTURES_URL: futures or httpx.Client(base_url=FUTURES_URL, timeout=8.0),
            SPOT_URL: spot or httpx.Client(base_url=SPOT_URL, timeout=8.0),
        }
        self._offset_ms: int | None = None

    def close(self) -> None:
        for client in self._clients.values():
            client.close()

    def __enter__(self) -> "BinanceAccountClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _get(self, base: str, path: str, params: dict[str, Any] | None = None, *, signed: bool):
        if (base, path) not in READ_ONLY_ENDPOINTS:
            raise PermissionError(f"{path} is not a read-only endpoint")
        query = dict(params or {})
        headers = {}
        if signed:
            query["timestamp"] = self._now_ms()
            query["recvWindow"] = RECV_WINDOW_MS
            encoded = urlencode(query)
            query_string = f"{encoded}&signature={self._sign(encoded)}"
            headers["X-MBX-APIKEY"] = self._key
        else:
            query_string = urlencode(query)
        url = f"{path}?{query_string}" if query_string else path
        try:
            response = self._clients[base].get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise BinanceApiError(f"cannot reach Binance: {exc}") from exc
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code >= 400:
            code = body.get("code") if isinstance(body, dict) else None
            msg = body.get("msg") if isinstance(body, dict) else response.text[:200]
            raise BinanceApiError(str(msg), code=code, status=response.status_code)
        return body

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    def _now_ms(self) -> int:
        if self._offset_ms is None:
            # Signed requests fail when the local clock drifts (common in WSL and VMs).
            try:
                server = self._get(FUTURES_URL, "/fapi/v1/time", signed=False)["serverTime"]
                self._offset_ms = int(server) - int(time.time() * 1000)
            except (BinanceApiError, KeyError, TypeError, ValueError) as exc:
                logger.warning("cannot read Binance server time: %s", exc)
                self._offset_ms = 0
        return int(time.time() * 1000) + self._offset_ms

    def permissions(self) -> KeyPermissions:
        data = self._get(SPOT_URL, "/sapi/v1/account/apiRestrictions", signed=True)
        return KeyPermissions(
            reading=bool(data.get("enableReading")),
            futures=bool(data.get("enableFutures")),
            spot_trading=bool(data.get("enableSpotAndMarginTrading")),
            withdrawals=bool(data.get("enableWithdrawals")),
            ip_restricted=bool(data.get("ipRestrict")),
        )

    def account(self) -> FuturesAccount:
        data = self._get(FUTURES_URL, "/fapi/v3/account", signed=True)
        assets = [
            AssetBalance(
                asset=str(a.get("asset")),
                wallet_balance=_dec(a.get("walletBalance")),
                unrealized_pnl=_dec(a.get("unrealizedProfit")),
                margin_balance=_dec(a.get("marginBalance")),
                available_balance=_dec(a.get("availableBalance")),
            )
            for a in data.get("assets", [])
            if _dec(a.get("walletBalance")) != 0 or _dec(a.get("marginBalance")) != 0
        ]
        return FuturesAccount(
            wallet_balance=_dec(data.get("totalWalletBalance")),
            unrealized_pnl=_dec(data.get("totalUnrealizedProfit")),
            margin_balance=_dec(data.get("totalMarginBalance")),
            available_balance=_dec(data.get("availableBalance")),
            assets=assets,
        )

    def positions(self) -> list[LivePosition]:
        data = self._get(FUTURES_URL, "/fapi/v2/positionRisk", signed=True)
        positions = []
        for p in data:
            amount = _dec(p.get("positionAmt"))
            if amount == 0:
                continue
            side = str(p.get("positionSide", "BOTH"))
            if side == "BOTH":
                side = "LONG" if amount > 0 else "SHORT"
            positions.append(
                LivePosition(
                    symbol=str(p.get("symbol")),
                    side=side,
                    quantity=abs(amount),
                    entry_price=_dec(p.get("entryPrice")),
                    mark_price=_dec(p.get("markPrice")),
                    unrealized_pnl=_dec(p.get("unRealizedProfit")),
                    leverage=int(_dec(p.get("leverage")) or 0),
                    liquidation_price=_dec(p.get("liquidationPrice")),
                    margin_type=str(p.get("marginType", "")),
                )
            )
        return positions

    def snapshot(self) -> FuturesAccount:
        account = self.account()
        return FuturesAccount(
            wallet_balance=account.wallet_balance,
            unrealized_pnl=account.unrealized_pnl,
            margin_balance=account.margin_balance,
            available_balance=account.available_balance,
            assets=account.assets,
            positions=self.positions(),
        )
