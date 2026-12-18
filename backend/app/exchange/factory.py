from app.core.config import Settings
from app.exchange.base import ExchangeAdapter
from app.exchange.paper import PaperExchangeAdapter


class LiveTradingForbidden(RuntimeError):
    """A real-money order would be placed without every check of ADR 0008 passing."""


def get_exchange_adapter(settings: Settings) -> ExchangeAdapter:
    """The server's default adapter (PAPER or TESTNET). Never a real-money adapter: REAL is
    per tenant and built only by services/trading_mode.py."""
    if not settings.paper_trading_enabled:
        raise LiveTradingForbidden("PAPER_TRADING_ENABLED must be true")
    if settings.execution_mode == "TESTNET":
        # Imported here so PAPER mode never builds an HTTP client.
        from app.exchange.binance_testnet import BinanceTestnetAdapter

        if not settings.binance_testnet_api_key or not settings.binance_testnet_api_secret:
            raise LiveTradingForbidden("testnet mode needs a testnet API key and secret")
        return BinanceTestnetAdapter(
            api_key=settings.binance_testnet_api_key.get_secret_value(),
            api_secret=settings.binance_testnet_api_secret.get_secret_value(),
            base_url=settings.binance_testnet_base_url,
        )
    return PaperExchangeAdapter()
