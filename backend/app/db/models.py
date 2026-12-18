import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import DecimalType

JsonType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Tenant(TimestampMixin, Base):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))


class SignalSource(TimestampMixin, Base):
    """A Telegram chat a tenant has explicitly trusted. Messages from anywhere else are dropped."""

    __tablename__ = "signal_sources"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "kind", "external_chat_id", name="uq_signal_sources_tenant_kind_chat"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    external_chat_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Signal(TimestampMixin, Base):
    __tablename__ = "signals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "source_id", "external_message_id", name="uq_signals_tenant_source_message"
        ),
        Index("ix_signals_tenant_hash_received", "tenant_id", "content_hash", "received_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("signal_sources.id", ondelete="RESTRICT")
    )
    external_message_id: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    raw_text: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32))
    reject_code: Mapped[str | None] = mapped_column(String(64))
    reject_detail: Mapped[str | None] = mapped_column(Text)

    symbol: Mapped[str | None] = mapped_column(String(32))
    side: Mapped[str | None] = mapped_column(String(8))
    entry_low: Mapped[Decimal | None] = mapped_column(DecimalType())
    entry_high: Mapped[Decimal | None] = mapped_column(DecimalType())
    stop_loss: Mapped[Decimal | None] = mapped_column(DecimalType())
    # True when the signal had no stop loss and the tenant's default % was used.
    stop_loss_is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    take_profits: Mapped[list[str] | None] = mapped_column(JsonType)
    leverage: Mapped[int | None] = mapped_column(Integer)


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "client_order_id", name="uq_orders_tenant_client_order_id"),
        UniqueConstraint("signal_id", name="uq_orders_signal_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    signal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("signals.id", ondelete="RESTRICT"))
    client_order_id: Mapped[str] = mapped_column(String(36))
    exchange: Mapped[str] = mapped_column(String(32))
    is_paper: Mapped[bool] = mapped_column(Boolean)
    symbol: Mapped[str] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(8))
    order_type: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[Decimal] = mapped_column(DecimalType())
    price: Mapped[Decimal | None] = mapped_column(DecimalType())
    leverage: Mapped[int] = mapped_column(Integer)
    stop_loss: Mapped[Decimal] = mapped_column(DecimalType())
    take_profits: Mapped[list[str]] = mapped_column(JsonType)
    status: Mapped[str] = mapped_column(String(32))
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    filled_quantity: Mapped[Decimal] = mapped_column(DecimalType(), default=Decimal(0))
    avg_fill_price: Mapped[Decimal | None] = mapped_column(DecimalType())


class TradeEvent(Base):
    """Append-only audit log: one row per state transition of a signal or order."""

    __tablename__ = "trade_events"
    __table_args__ = (
        Index("ix_trade_events_tenant_entity", "tenant_id", "entity_type", "entity_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    from_state: Mapped[str | None] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TenantSettings(TimestampMixin, Base):
    """Risk and paper-account settings a tenant can change from the dashboard.

    Created from the environment defaults on first use. Live trading is not a setting here
    and never will be: it is fixed off in the environment and the code.
    """

    __tablename__ = "tenant_settings"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    paper_starting_balance: Mapped[Decimal] = mapped_column(DecimalType())
    risk_per_trade_pct: Mapped[Decimal] = mapped_column(DecimalType())
    max_leverage: Mapped[int] = mapped_column(Integer)
    default_leverage: Mapped[int] = mapped_column(Integer)
    max_stop_loss_distance_pct: Mapped[Decimal] = mapped_column(DecimalType())
    max_signal_age_seconds: Mapped[int] = mapped_column(Integer)
    # Empty list means any USDT symbol.
    allowed_symbols: Mapped[list[str]] = mapped_column(JsonType)
    # False = signal-evaluation mode: limits off, constant risk per signal (paper only).
    enforce_risk_limits: Mapped[bool] = mapped_column(Boolean, default=True)
    # RISK (risk % per trade) or FIXED_MARGIN (fixed USDT margin, loss capped at risk %).
    position_sizing: Mapped[str] = mapped_column(String(16), default="RISK")
    fixed_margin_usdt: Mapped[Decimal] = mapped_column(DecimalType(), default=Decimal("10"))
    # Off: signals without a stop loss are rejected. On: a stop is placed this % from entry.
    default_stop_loss_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    default_stop_loss_pct: Mapped[Decimal] = mapped_column(DecimalType(), default=Decimal("5"))
    # On: once TP1 fills, the stop of the rest of the position moves to the entry price.
    move_stop_to_entry_after_tp1: Mapped[bool] = mapped_column(Boolean, default=False)
    # PAPER, TESTNET or REAL. REAL is set only through services/trading_mode.py (ADR 0008).
    execution_mode: Mapped[str] = mapped_column(String(8), default="PAPER")
    # REAL-mode guards. A new real entry is refused when it would break one of them.
    live_max_margin_usdt: Mapped[Decimal] = mapped_column(DecimalType(), default=Decimal("10"))
    live_daily_loss_limit_usdt: Mapped[Decimal] = mapped_column(
        DecimalType(), default=Decimal("20")
    )
    live_max_open_positions: Mapped[int] = mapped_column(Integer, default=3)


class Position(TimestampMixin, Base):
    """A paper position opened by a filled entry order and closed by stop loss / take profit."""

    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_positions_order_id"),
        Index("ix_positions_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    signal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("signals.id", ondelete="RESTRICT"))
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    symbol: Mapped[str] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(8))
    entry_price: Mapped[Decimal] = mapped_column(DecimalType())
    quantity: Mapped[Decimal] = mapped_column(DecimalType())
    remaining_quantity: Mapped[Decimal] = mapped_column(DecimalType())
    leverage: Mapped[int] = mapped_column(Integer)
    # Current stop; it can move (breakeven). initial_stop_loss keeps the stop it opened with.
    stop_loss: Mapped[Decimal] = mapped_column(DecimalType())
    initial_stop_loss: Mapped[Decimal | None] = mapped_column(DecimalType())
    # Copied from the tenant settings when the position opens, so a later settings change
    # never alters an open trade.
    move_stop_to_entry_after_tp1: Mapped[bool] = mapped_column(Boolean, default=False)
    # True when the entry was a real-money order (REAL mode). Kept out of the paper account.
    is_live: Mapped[bool] = mapped_column(Boolean, default=False)
    take_profits: Mapped[list[str]] = mapped_column(JsonType)
    take_profits_hit: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16))
    close_reason: Mapped[str | None] = mapped_column(String(32))
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalType(), default=Decimal(0))
    last_mark_price: Mapped[Decimal | None] = mapped_column(DecimalType())
    last_mark_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DashboardLogin(TimestampMixin, Base):
    """The dashboard password of a tenant (scrypt hash). Set from the server CLI only."""

    __tablename__ = "dashboard_logins"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    password_hash: Mapped[str] = mapped_column(String(255))
    password_set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExchangeCredential(TimestampMixin, Base):
    """A tenant's exchange API key, encrypted at rest (app.core.secrets).

    Used read-only (balances, positions, key permissions). Nothing in TradePilot places
    orders with it: live trading stays off in the environment and the code.
    """

    __tablename__ = "exchange_credentials"
    __table_args__ = (
        UniqueConstraint("tenant_id", "exchange", name="uq_exchange_credentials_tenant_exchange"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    exchange: Mapped[str] = mapped_column(String(32))
    api_key_encrypted: Mapped[str] = mapped_column(Text)
    api_secret_encrypted: Mapped[str] = mapped_column(Text)
    # Start and end of the API key, safe to show. The secret is never shown again.
    api_key_hint: Mapped[str] = mapped_column(String(32))
    # Key restrictions reported by the exchange when the key was checked.
    permissions: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TelegramAccount(TimestampMixin, Base):
    """The Telegram account the listener reads signals with, set up from the dashboard.

    api_hash and the login session are encrypted. The session is a full login to the
    account. session_version goes up on every login or logout so the listener reconnects.
    """

    __tablename__ = "telegram_accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), unique=True
    )
    api_id: Mapped[int] = mapped_column(Integer)
    api_hash_encrypted: Mapped[str] = mapped_column(Text)
    session_encrypted: Mapped[str | None] = mapped_column(Text)
    session_version: Mapped[int] = mapped_column(Integer, default=0)
    user_id: Mapped[str | None] = mapped_column(String(32))
    display_name: Mapped[str | None] = mapped_column(String(200))
    username: Mapped[str | None] = mapped_column(String(64))
    phone_hint: Mapped[str | None] = mapped_column(String(32))
    logged_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
