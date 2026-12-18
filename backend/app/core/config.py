import uuid
from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.risk import RiskLimits

# Hosts of Binance's USD-M Futures test environment (fake funds). Nothing else is accepted
# for TESTNET mode, so a mainnet URL can never be configured by mistake.
TESTNET_HOSTS = frozenset({"demo-fapi.binance.com", "testnet.binancefuture.com"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    app_env: str = "development"
    database_url: str = "postgresql+psycopg://tradepilot:tradepilot@localhost:5432/tradepilot"
    redis_url: str = "redis://localhost:6379/0"
    signal_queue_key: str = "tradepilot:signals:inbox"

    # Trading safety switches. Startup fails unless paper is on and live is off.
    paper_trading_enabled: bool = True
    live_trading_enabled: bool = False

    # PAPER: orders are simulated in-process. TESTNET: orders go to Binance's USD-M Futures
    # test environment (fake funds) with the testnet key below. Real money is never possible.
    execution_mode: Literal["PAPER", "TESTNET"] = "PAPER"
    binance_testnet_base_url: str = "https://demo-fapi.binance.com"
    binance_testnet_api_key: SecretStr | None = None
    binance_testnet_api_secret: SecretStr | None = None
    # A testnet entry order that has not filled after this long is cancelled.
    testnet_entry_timeout_seconds: int = Field(default=3600, ge=60, le=7 * 86400)

    paper_starting_balance_usdt: Decimal = Field(default=Decimal("10000"), gt=0)
    # Only technical bounds: the trader chooses the style; the dashboard warns on risky values.
    risk_per_trade_pct: Decimal = Field(default=Decimal("1"), gt=0, le=100)
    position_sizing: Literal["RISK", "FIXED_MARGIN"] = "RISK"
    fixed_margin_usdt: Decimal = Field(default=Decimal("10"), gt=0)
    # Signals without a stop loss are rejected unless this is on; then the stop is placed
    # default_stop_loss_pct % from the entry and the trade is marked as using it.
    default_stop_loss_enabled: bool = False
    default_stop_loss_pct: Decimal = Field(default=Decimal("5"), gt=0, lt=100)
    # Move the stop of the rest of a position to its entry once TP1 fills (paper).
    move_stop_to_entry_after_tp1: bool = False
    max_leverage: int = Field(default=20, ge=1, le=125)
    default_leverage: int = Field(default=5, ge=1, le=125)
    max_stop_loss_distance_pct: Decimal = Field(default=Decimal("15"), gt=0, lt=100)
    # Comma-separated, e.g. "BTCUSDT,ETHUSDT". Empty means any USDT symbol.
    allowed_symbols: str = ""
    duplicate_signal_window_seconds: int = Field(default=600, ge=0)
    # Signals older than this (by Telegram send time) are never executed.
    max_signal_age_seconds: int = Field(default=300, ge=10, le=86400)
    max_signal_length: int = Field(default=4000, ge=1, le=20000)
    # Seconds between mark-price checks of open paper positions.
    position_poll_seconds: int = Field(default=3, ge=1, le=60)

    # Telegram listener (user account via MTProto). Only the listener needs these.
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    # Telethon adds ".session". This file is a full login to the account: keep it secret.
    telegram_session_name: str = ".secrets/telegram"
    # The tenant that this Telegram account feeds signals into.
    telegram_tenant_id: uuid.UUID | None = None
    telegram_source_refresh_seconds: int = Field(default=60, ge=5)
    # How long a web login (code sent, waiting for the code or 2FA password) stays valid.
    telegram_login_ttl_seconds: int = Field(default=600, ge=60, le=3600)

    # Encrypts credentials entered on the dashboard. Leave empty to use a key file that is
    # created on first use (keep it with the Telegram session; both are secrets).
    secrets_key: SecretStr | None = None
    secrets_key_file: str = ".secrets/secrets.key"

    @model_validator(mode="after")
    def _enforce_safety(self) -> "Settings":
        if self.live_trading_enabled:
            raise ValueError(
                "LIVE_TRADING_ENABLED must be false: real-money execution is not approved."
            )
        if not self.paper_trading_enabled:
            raise ValueError("PAPER_TRADING_ENABLED must be true.")
        if self.execution_mode == "TESTNET":
            url = urlparse(self.binance_testnet_base_url)
            if url.scheme != "https" or url.hostname not in TESTNET_HOSTS:
                raise ValueError(
                    "BINANCE_TESTNET_BASE_URL must be a Binance testnet host: "
                    + ", ".join(sorted(TESTNET_HOSTS))
                )
            if not self.binance_testnet_api_key or not self.binance_testnet_api_secret:
                raise ValueError(
                    "EXECUTION_MODE=TESTNET needs BINANCE_TESTNET_API_KEY and "
                    "BINANCE_TESTNET_API_SECRET."
                )
        if self.default_leverage > self.max_leverage:
            raise ValueError("DEFAULT_LEVERAGE cannot exceed MAX_LEVERAGE.")
        return self

    def risk_limits(self) -> RiskLimits:
        symbols = frozenset(s.strip().upper() for s in self.allowed_symbols.split(",") if s.strip())
        return RiskLimits(
            max_leverage=self.max_leverage,
            default_leverage=self.default_leverage,
            risk_per_trade_pct=self.risk_per_trade_pct,
            max_stop_loss_distance_pct=self.max_stop_loss_distance_pct,
            allowed_symbols=symbols or None,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
