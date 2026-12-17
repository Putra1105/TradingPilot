from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator


class BinanceKeyIn(BaseModel):
    api_key: SecretStr = Field(min_length=16, max_length=128)
    api_secret: SecretStr = Field(min_length=16, max_length=128)

    @field_validator("api_key", "api_secret")
    @classmethod
    def _no_spaces(cls, value: SecretStr) -> SecretStr:
        text = value.get_secret_value().strip()
        if not text.isalnum():
            raise ValueError("hanya huruf dan angka (cek spasi atau karakter yang ikut tersalin)")
        return SecretStr(text)


class BinanceStatusOut(BaseModel):
    connected: bool
    api_key_hint: str | None = None
    permissions: dict[str, Any] | None = None
    verified_at: datetime | None = None
    warnings: list[str] = []
    # Reported, never changeable here: live order execution is not part of TradePilot yet.
    live_trading_enabled: bool = False


class AssetBalanceOut(BaseModel):
    asset: str
    wallet_balance: Decimal
    unrealized_pnl: Decimal
    margin_balance: Decimal
    available_balance: Decimal


class LivePositionOut(BaseModel):
    symbol: str
    side: str
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    leverage: int
    liquidation_price: Decimal
    margin_type: str


class BinanceAccountOut(BaseModel):
    wallet_balance: Decimal
    unrealized_pnl: Decimal
    margin_balance: Decimal
    available_balance: Decimal
    assets: list[AssetBalanceOut]
    positions: list[LivePositionOut]
    fetched_at: datetime


class TelegramCredentialsIn(BaseModel):
    api_id: int = Field(gt=0, lt=2**31)
    api_hash: SecretStr

    @field_validator("api_hash")
    @classmethod
    def _hex32(cls, value: SecretStr) -> SecretStr:
        text = value.get_secret_value().strip().lower()
        if len(text) != 32 or any(c not in "0123456789abcdef" for c in text):
            raise ValueError("API Hash berisi 32 karakter huruf a-f dan angka")
        return SecretStr(text)


class TelegramPhoneIn(BaseModel):
    phone: str = Field(min_length=1, max_length=32)


class TelegramCodeIn(BaseModel):
    code: SecretStr = Field(min_length=4, max_length=16)


class TelegramPasswordIn(BaseModel):
    password: SecretStr = Field(min_length=1, max_length=256)


class ListenerStateOut(BaseModel):
    online: bool
    last_seen: datetime | None = None
    state: (
        Literal["waiting_login", "connecting", "listening", "session_invalid", "error"] | None
    ) = None
    detail: str | None = None
    source: Literal["web", "file"] | None = None
    user: str | None = None


class TelegramStatusOut(BaseModel):
    # False when this tenant is not the one the server's listener feeds (TELEGRAM_TENANT_ID).
    available: bool
    configured: bool = False
    api_id: int | None = None
    logged_in: bool = False
    display_name: str | None = None
    username: str | None = None
    user_id: str | None = None
    phone_hint: str | None = None
    logged_in_at: datetime | None = None
    pending_step: Literal["code", "password"] | None = None
    pending_phone_hint: str | None = None
    pending_code_type: str | None = None
    listener: ListenerStateOut
