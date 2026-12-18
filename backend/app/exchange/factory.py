from app.core.config import Settings
from app.exchange.base import ExchangeAdapter
from app.exchange.paper import PaperExchangeAdapter


class LiveTradingForbidden(RuntimeError):
    pass


def get_exchange_adapter(settings: Settings) -> ExchangeAdapter:
    # Settings validation already refuses live mode; this is a second, independent guard.
    if settings.live_trading_enabled or not settings.paper_trading_enabled:
        raise LiveTradingForbidden("only paper or testnet trading is allowed")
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
