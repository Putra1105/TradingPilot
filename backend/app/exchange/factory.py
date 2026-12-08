from app.core.config import Settings
from app.exchange.base import ExchangeAdapter
from app.exchange.paper import PaperExchangeAdapter


class LiveTradingForbidden(RuntimeError):
    pass


def get_exchange_adapter(settings: Settings) -> ExchangeAdapter:
    # Settings validation already refuses live mode; this is a second, independent guard.
    if settings.live_trading_enabled or not settings.paper_trading_enabled:
        raise LiveTradingForbidden("only paper trading is allowed")
    return PaperExchangeAdapter()
