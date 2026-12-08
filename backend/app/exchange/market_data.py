"""Read-only market prices. Public endpoints only: no API key, no account access."""

import logging
from abc import ABC, abstractmethod
from decimal import Decimal, InvalidOperation

import httpx

logger = logging.getLogger(__name__)


class MarketDataProvider(ABC):
    @abstractmethod
    def mark_prices(self, symbols: set[str]) -> dict[str, Decimal]:
        """Current mark price per symbol. Symbols that cannot be priced are left out."""


class BinanceFuturesMarketData(MarketDataProvider):
    """Mark prices from Binance USD-M Futures public market data (GET /fapi/v1/premiumIndex)."""

    BASE_URL = "https://fapi.binance.com"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(base_url=self.BASE_URL, timeout=5.0)

    def mark_prices(self, symbols: set[str]) -> dict[str, Decimal]:
        prices: dict[str, Decimal] = {}
        for symbol in sorted(symbols):
            try:
                response = self._client.get("/fapi/v1/premiumIndex", params={"symbol": symbol})
                response.raise_for_status()
                # Binance sends prices as JSON strings, so Decimal gets the exact value.
                price = Decimal(str(response.json()["markPrice"]))
            except (httpx.HTTPError, KeyError, ValueError, InvalidOperation) as exc:
                logger.warning("no mark price for %s: %s", symbol, exc)
                continue
            if price > 0:
                prices[symbol] = price
        return prices

    def close(self) -> None:
        self._client.close()
