"""Per-tenant risk settings and the trading account: paper (simulated balance) or REAL
(the Binance futures balance, read by the caller and passed in)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Order, Position, TenantSettings, TradeEvent
from app.domain.enums import OrderStatus, PositionStatus
from app.domain.risk import RiskLimits
from app.exchange.paper import PaperExchangeAdapter

EDITABLE_FIELDS = (
    "paper_starting_balance",
    "risk_per_trade_pct",
    "max_leverage",
    "default_leverage",
    "max_stop_loss_distance_pct",
    "max_signal_age_seconds",
    "allowed_symbols",
    "enforce_risk_limits",
    "position_sizing",
    "fixed_margin_usdt",
    "default_stop_loss_enabled",
    "default_stop_loss_pct",
    "step_stop_after_tp",
    "live_max_margin_usdt",
    "live_daily_loss_limit_usdt",
    "live_max_open_positions",
)

MODES = ("PAPER", "TESTNET", "REAL")


@dataclass(frozen=True, slots=True)
class LiveGuard:
    """REAL-mode limits, checked before every real entry (services/execution.py)."""

    max_margin_usdt: Decimal
    daily_loss_limit_usdt: Decimal
    max_open_positions: int
    # Realized PnL of real positions today (UTC), negative when losing.
    realized_today: Decimal
    open_positions: int


@dataclass(frozen=True, slots=True)
class TradingContext:
    limits: RiskLimits
    # Balance that sets the risk budget. In evaluation mode this is the starting balance, so
    # every signal is sized with the same risk and groups can be compared fairly.
    balance: Decimal
    available_margin: Decimal | None
    max_signal_age: timedelta
    # None: signals without a stop loss are rejected.
    default_stop_loss_pct: Decimal | None = None
    # PAPER, TESTNET or REAL. live_guard is set (and required) in REAL only.
    mode: str = "PAPER"
    live_guard: LiveGuard | None = None


def get_or_create_settings(
    session: Session, tenant_id: uuid.UUID, defaults: Settings
) -> TenantSettings:
    row = session.get(TenantSettings, tenant_id)
    if row is None:
        row = TenantSettings(
            tenant_id=tenant_id,
            paper_starting_balance=defaults.paper_starting_balance_usdt,
            risk_per_trade_pct=defaults.risk_per_trade_pct,
            max_leverage=defaults.max_leverage,
            default_leverage=defaults.default_leverage,
            max_stop_loss_distance_pct=defaults.max_stop_loss_distance_pct,
            max_signal_age_seconds=defaults.max_signal_age_seconds,
            allowed_symbols=sorted(defaults.risk_limits().allowed_symbols or []),
            enforce_risk_limits=True,
            position_sizing=defaults.position_sizing,
            fixed_margin_usdt=defaults.fixed_margin_usdt,
            default_stop_loss_enabled=defaults.default_stop_loss_enabled,
            default_stop_loss_pct=defaults.default_stop_loss_pct,
            step_stop_after_tp=defaults.step_stop_after_tp,
            execution_mode=defaults.execution_mode,
            live_max_margin_usdt=Decimal("10"),
            live_daily_loss_limit_usdt=Decimal("20"),
            live_max_open_positions=3,
        )
        session.add(row)
        session.flush()
    return row


def update_settings(session: Session, row: TenantSettings, changes: dict[str, Any]) -> dict:
    """Apply already-validated changes and audit them. Returns {field: [old, new]}."""
    diff: dict[str, list[Any]] = {}
    for field, new in changes.items():
        if field not in EDITABLE_FIELDS:
            raise ValueError(f"{field} is not editable")
        old = getattr(row, field)
        if old != new:
            diff[field] = [
                str(old) if isinstance(old, Decimal) else old,
                str(new) if isinstance(new, Decimal) else new,
            ]
            setattr(row, field, new)
    if diff:
        session.add(
            TradeEvent(
                tenant_id=row.tenant_id,
                entity_type="settings",
                entity_id=row.tenant_id,
                from_state=None,
                to_state="UPDATED",
                payload=diff,
            )
        )
    return diff


def risk_limits(row: TenantSettings, *, paper: bool = True) -> RiskLimits:
    return RiskLimits(
        # Limits can only be switched off for paper trading.
        enforce=row.enforce_risk_limits or not paper,
        sizing_mode=row.position_sizing,
        fixed_margin_usdt=row.fixed_margin_usdt,
        max_leverage=row.max_leverage,
        default_leverage=row.default_leverage,
        risk_per_trade_pct=row.risk_per_trade_pct,
        max_stop_loss_distance_pct=row.max_stop_loss_distance_pct,
        allowed_symbols=frozenset(row.allowed_symbols) or None,
    )


def realized_pnl_total(session: Session, tenant_id: uuid.UUID, *, live: bool = False) -> Decimal:
    """Realized PnL of the paper account (default) or of real-money positions."""
    values = session.scalars(
        select(Position.realized_pnl).where(
            Position.tenant_id == tenant_id, Position.is_live.is_(live)
        )
    )
    return sum(values, Decimal(0))


def open_positions(session: Session, tenant_id: uuid.UUID, *, live: bool = False) -> list[Position]:
    return list(
        session.scalars(
            select(Position).where(
                Position.tenant_id == tenant_id,
                Position.status == PositionStatus.OPEN,
                Position.is_live.is_(live),
            )
        )
    )


def live_realized_today(session: Session, tenant_id: uuid.UUID, now: datetime) -> Decimal:
    """Realized PnL of real positions closed today (UTC) or still open (their TP fills)."""
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    values = session.scalars(
        select(Position.realized_pnl).where(
            Position.tenant_id == tenant_id,
            Position.is_live.is_(True),
            or_(Position.status == PositionStatus.OPEN, Position.closed_at >= day_start),
        )
    )
    return sum(values, Decimal(0))


def margin_in_use(positions: list[Position]) -> Decimal:
    return sum((p.remaining_quantity * p.entry_price / p.leverage for p in positions), Decimal(0))


def waiting_entry_margin(session: Session, tenant_id: uuid.UUID) -> Decimal:
    """Margin reserved by paper entries that wait for the price to reach their zone."""
    orders = session.scalars(
        select(Order).where(
            Order.tenant_id == tenant_id,
            Order.exchange == PaperExchangeAdapter.name,
            Order.status == OrderStatus.SUBMITTED,
        )
    )
    return sum(
        (o.quantity * o.price / o.leverage for o in orders if o.price is not None), Decimal(0)
    )


def load_trading_context(
    session: Session,
    tenant_id: uuid.UUID,
    defaults: Settings,
    *,
    live_balance: Decimal | None = None,
    live_available: Decimal | None = None,
    now: datetime | None = None,
    force_paper: bool = False,
) -> TradingContext:
    """Sizing context of the tenant's current mode.

    REAL: risk limits always on, the balance and free margin are Binance's (live_balance /
    live_available, read by the caller), and the REAL guards are attached. Without a live
    balance a REAL context has none, and services/execution.py refuses to place an order.
    """
    row = get_or_create_settings(session, tenant_id, defaults)
    mode = row.execution_mode if row.execution_mode in MODES else "PAPER"
    if force_paper:
        # REAL is chosen but not usable right now: validate the signal on the paper account
        # so it is recorded; execution then refuses it (LIVE_NOT_READY).
        mode = "PAPER"
    max_age = timedelta(seconds=row.max_signal_age_seconds)
    default_stop = row.default_stop_loss_pct if row.default_stop_loss_enabled else None
    if mode == "REAL":
        limits = risk_limits(row, paper=False)
        guard = None
        if live_balance is not None:
            guard = LiveGuard(
                max_margin_usdt=row.live_max_margin_usdt,
                daily_loss_limit_usdt=row.live_daily_loss_limit_usdt,
                max_open_positions=row.live_max_open_positions,
                realized_today=live_realized_today(session, tenant_id, now or datetime.now(UTC)),
                open_positions=len(open_positions(session, tenant_id, live=True)),
            )
        return TradingContext(
            limits=limits,
            balance=live_balance if live_balance is not None else Decimal(0),
            available_margin=live_available if live_available is not None else Decimal(0),
            max_signal_age=max_age,
            default_stop_loss_pct=default_stop,
            mode=mode,
            live_guard=guard,
        )
    limits = risk_limits(row, paper=True)
    if not limits.enforce:
        return TradingContext(
            limits=limits,
            balance=row.paper_starting_balance,
            available_margin=None,
            max_signal_age=max_age,
            default_stop_loss_pct=default_stop,
            mode=mode,
        )
    balance = row.paper_starting_balance + realized_pnl_total(session, tenant_id)
    return TradingContext(
        limits=limits,
        balance=balance,
        available_margin=balance
        - margin_in_use(open_positions(session, tenant_id))
        - waiting_entry_margin(session, tenant_id),
        max_signal_age=max_age,
        default_stop_loss_pct=default_stop,
        mode=mode,
    )
