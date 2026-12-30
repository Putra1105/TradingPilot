import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.api import TradeEventOut
from app.schemas.types import Money

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,15}USDT$")


class _ReadModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SettingsOut(_ReadModel):
    paper_starting_balance: Money
    risk_per_trade_pct: Money
    max_leverage: int
    default_leverage: int
    max_stop_loss_distance_pct: Money
    max_signal_age_seconds: int
    allowed_symbols: list[str]
    enforce_risk_limits: bool
    position_sizing: str
    fixed_margin_usdt: Money
    default_stop_loss_enabled: bool
    default_stop_loss_pct: Money
    step_stop_after_tp: bool
    live_max_margin_usdt: Money
    live_daily_loss_limit_usdt: Money
    live_max_open_positions: int
    # Read-only here: changed through /api/v1/trading/mode (REAL needs extra checks).
    execution_mode: str
    # Read-only: fixed by the environment and code, never editable from the dashboard.
    paper_trading_enabled: bool
    live_trading_enabled: bool
    updated_at: datetime


class SettingsUpdate(BaseModel):
    """Partial update. Only technical bounds are enforced (100 % risk loses the whole
    balance, Binance caps leverage at 125x, a stop cannot be 100 % away). Risky but valid
    values are allowed; the dashboard warns about them before saving."""

    model_config = ConfigDict(extra="forbid")

    paper_starting_balance: Money | None = Field(default=None, gt=0, le=Decimal("1000000000"))
    risk_per_trade_pct: Money | None = Field(default=None, gt=0, le=100)
    max_leverage: int | None = Field(default=None, ge=1, le=125)
    default_leverage: int | None = Field(default=None, ge=1, le=125)
    max_stop_loss_distance_pct: Money | None = Field(default=None, gt=0, lt=100)
    max_signal_age_seconds: int | None = Field(default=None, ge=10, le=86400)
    allowed_symbols: list[str] | None = Field(default=None, max_length=500)
    enforce_risk_limits: bool | None = None
    position_sizing: Literal["RISK", "FIXED_MARGIN"] | None = None
    fixed_margin_usdt: Money | None = Field(default=None, gt=0, le=Decimal("1000000000"))
    default_stop_loss_enabled: bool | None = None
    default_stop_loss_pct: Money | None = Field(default=None, gt=0, lt=100)
    step_stop_after_tp: bool | None = None
    live_max_margin_usdt: Money | None = Field(default=None, gt=0, le=Decimal("1000000"))
    live_daily_loss_limit_usdt: Money | None = Field(default=None, gt=0, le=Decimal("1000000"))
    live_max_open_positions: int | None = Field(default=None, ge=1, le=50)

    @field_validator("allowed_symbols")
    @classmethod
    def _symbols(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = sorted({s.strip().upper() for s in value if s.strip()})
        bad = [s for s in cleaned if not _SYMBOL_RE.match(s)]
        if bad:
            raise ValueError(f"not USDT futures symbols: {bad}")
        return cleaned


class PositionOut(_ReadModel):
    id: uuid.UUID
    signal_id: uuid.UUID
    source_id: uuid.UUID | None = None
    source_name: str | None = None
    symbol: str
    side: str
    entry_price: Money
    quantity: Money
    remaining_quantity: Money
    leverage: int
    stop_loss: Money
    # The stop it opened with; differs from stop_loss once the stop moved to the entry.
    initial_stop_loss: Money | None = None
    step_stop_after_tp: bool = False
    # Real-money position (REAL mode).
    is_live: bool = False
    stop_loss_is_default: bool = False
    take_profits: list[Money]
    take_profits_hit: int
    status: str
    close_reason: str | None
    realized_pnl: Money
    # ROE, as Binance shows it: PnL as a % of margin. Realized uses the initial margin,
    # unrealized the margin still held by the open remainder.
    realized_pnl_pct: Money | None
    unrealized_pnl: Money | None
    unrealized_pnl_pct: Money | None
    margin: Money
    liquidation_price: Money
    initial_risk: Money
    r_multiple: Money | None
    last_mark_price: Money | None
    last_mark_at: datetime | None
    opened_at: datetime
    closed_at: datetime | None


class WaitingEntryOut(BaseModel):
    """An entry order that has not filled yet."""

    id: uuid.UUID
    source_name: str | None
    symbol: str
    side: str
    leverage: int
    is_live: bool
    entry_low: Money | None
    entry_high: Money | None
    price: Money | None
    stop_loss: Money
    take_profits: list[Money]
    created_at: datetime
    expires_at: datetime


class PositionDetailOut(PositionOut):
    events: list[TradeEventOut]


class ComponentStatus(BaseModel):
    last_seen: datetime | None
    online: bool


class SummaryOut(BaseModel):
    paper_trading_enabled: bool
    live_trading_enabled: bool
    # The tenant's mode. The figures below are the paper account's; real positions are in
    # the position lists (is_live) and the real balance on the Koneksi page.
    execution_mode: str = "PAPER"
    live_open_positions: int = 0
    starting_balance: Money
    realized_pnl: Money
    realized_pnl_pct: Money | None  # of the starting balance
    balance: Money
    unrealized_pnl: Money
    unrealized_pnl_pct: Money | None  # of the current balance
    equity: Money
    equity_change_pct: Money | None  # equity versus the starting balance
    margin_in_use: Money
    available_margin: Money
    open_positions: int
    closed_positions: int
    wins: int
    losses: int
    win_rate_pct: Money | None
    signals_24h: dict[str, int]
    rejections_24h: dict[str, int]
    components: dict[str, ComponentStatus]


class SourceOut(_ReadModel):
    id: uuid.UUID
    kind: str
    external_chat_id: str
    name: str
    enabled: bool
    created_at: datetime


class SourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    external_chat_id: str = Field(pattern=r"^-?\d{1,20}$")
    name: str = Field(min_length=1, max_length=200)


class SourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    enabled: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)


class SourcePerformanceOut(BaseModel):
    source_id: uuid.UUID
    name: str
    external_chat_id: str
    enabled: bool
    messages: int
    non_signals: int  # announcements, teasers, chat: not trade signals
    signals: int
    executed: int
    waiting_entries: int  # accepted, the price has not reached the zone yet
    unfilled_entries: int  # cancelled without a fill
    invalid_signals: int  # real signals that were broken or ambiguous (the group's fault)
    blocked_by_limits: int  # real signals stopped by the trader's own limits
    invalid_pct: Money | None
    rejection_reasons: dict[str, int]
    open_positions: int
    closed_trades: int
    wins: int
    losses: int
    win_rate_pct: Money | None
    take_profit_closes: int
    stop_loss_closes: int
    breakeven_closes: int
    trailing_stop_closes: int
    liquidations: int
    realized_pnl: Money
    unrealized_pnl: Money
    avg_roe_pct: Money | None
    avg_r: Money | None
    total_r: Money | None


class CandidateChatOut(BaseModel):
    chat_id: str
    title: str | None
    last_seen: datetime


def settings_payload(row: Any, *, paper: bool, live: bool) -> SettingsOut:
    return SettingsOut.model_validate(
        {
            **{f: getattr(row, f) for f in SettingsOut.model_fields if hasattr(row, f)},
            "paper_trading_enabled": paper,
            "live_trading_enabled": live,
        }
    )
