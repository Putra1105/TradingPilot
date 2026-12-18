from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.exchange.factory import LiveTradingForbidden, get_exchange_adapter
from app.exchange.paper import PaperExchangeAdapter


def test_defaults_are_paper_only() -> None:
    settings = Settings(_env_file=None)
    assert settings.paper_trading_enabled is True
    assert settings.live_trading_enabled is False
    assert isinstance(settings.risk_per_trade_pct, Decimal)


def test_live_trading_is_only_a_server_permission() -> None:
    # LIVE_TRADING_ENABLED lets the dashboard offer REAL mode (ADR 0008); paper stays on.
    settings = Settings(_env_file=None, live_trading_enabled=True)
    assert settings.live_trading_enabled is True
    assert settings.paper_trading_enabled is True


def test_paper_trading_cannot_be_disabled() -> None:
    with pytest.raises(ValidationError, match="PAPER_TRADING_ENABLED"):
        Settings(_env_file=None, paper_trading_enabled=False)


def test_live_permission_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    assert Settings(_env_file=None).live_trading_enabled is True


def test_default_leverage_cannot_exceed_max() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, max_leverage=10, default_leverage=20)


def test_risk_pct_has_only_technical_bounds() -> None:
    assert Settings(_env_file=None, risk_per_trade_pct=Decimal("10")).risk_per_trade_pct == 10
    with pytest.raises(ValidationError):
        Settings(_env_file=None, risk_per_trade_pct=Decimal("101"))
    with pytest.raises(ValidationError):
        Settings(_env_file=None, risk_per_trade_pct=Decimal("0"))


def test_allowed_symbols_parsed() -> None:
    limits = Settings(_env_file=None, allowed_symbols=" btcusdt, ETHUSDT ,").risk_limits()
    assert limits.allowed_symbols == frozenset({"BTCUSDT", "ETHUSDT"})
    assert Settings(_env_file=None).risk_limits().allowed_symbols is None


def test_factory_returns_paper_adapter() -> None:
    adapter = get_exchange_adapter(Settings(_env_file=None))
    assert isinstance(adapter, PaperExchangeAdapter)
    assert adapter.is_live is False


def test_factory_never_builds_a_live_adapter() -> None:
    # REAL is per tenant (services/trading_mode.py); the server default never is.
    adapter = get_exchange_adapter(Settings(_env_file=None, live_trading_enabled=True))
    assert adapter.is_live is False
    unsafe = Settings.model_construct(live_trading_enabled=True, paper_trading_enabled=False)
    with pytest.raises(LiveTradingForbidden):
        get_exchange_adapter(unsafe)
