from decimal import Decimal
from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.risk import RiskLimits


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    database_url: str = "postgresql+psycopg://tradepilot:tradepilot@localhost:5432/tradepilot"
    redis_url: str = "redis://localhost:6379/0"
    signal_queue_key: str = "tradepilot:signals:inbox"

    # Trading safety switches. Startup fails unless paper is on and live is off.
    paper_trading_enabled: bool = True
    live_trading_enabled: bool = False

    paper_starting_balance_usdt: Decimal = Field(default=Decimal("10000"), gt=0)
    risk_per_trade_pct: Decimal = Field(default=Decimal("1"), gt=0, le=5)
    max_leverage: int = Field(default=20, ge=1, le=125)
    default_leverage: int = Field(default=5, ge=1, le=125)
    max_stop_loss_distance_pct: Decimal = Field(default=Decimal("15"), gt=0, le=50)
    # Comma-separated, e.g. "BTCUSDT,ETHUSDT". Empty means any USDT symbol.
    allowed_symbols: str = ""
    duplicate_signal_window_seconds: int = Field(default=600, ge=0)
    max_signal_length: int = Field(default=4000, ge=1, le=20000)

    @model_validator(mode="after")
    def _enforce_safety(self) -> "Settings":
        if self.live_trading_enabled:
            raise ValueError(
                "LIVE_TRADING_ENABLED must be false: real-money execution is not approved."
            )
        if not self.paper_trading_enabled:
            raise ValueError("PAPER_TRADING_ENABLED must be true.")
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
