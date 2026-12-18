"""Per-tenant risk settings and the paper account (balance, margin in use)."""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Position, TenantSettings, TradeEvent
from app.domain.enums import PositionStatus
from app.domain.risk import RiskLimits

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
    "move_stop_to_entry_after_tp1",
)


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
            move_stop_to_entry_after_tp1=defaults.move_stop_to_entry_after_tp1,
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


def realized_pnl_total(session: Session, tenant_id: uuid.UUID) -> Decimal:
    values = session.scalars(select(Position.realized_pnl).where(Position.tenant_id == tenant_id))
    return sum(values, Decimal(0))


def open_positions(session: Session, tenant_id: uuid.UUID) -> list[Position]:
    return list(
        session.scalars(
            select(Position).where(
                Position.tenant_id == tenant_id, Position.status == PositionStatus.OPEN
            )
        )
    )


def margin_in_use(positions: list[Position]) -> Decimal:
    return sum((p.remaining_quantity * p.entry_price / p.leverage for p in positions), Decimal(0))


def load_trading_context(
    session: Session, tenant_id: uuid.UUID, defaults: Settings
) -> TradingContext:
    row = get_or_create_settings(session, tenant_id, defaults)
    paper = defaults.paper_trading_enabled and not defaults.live_trading_enabled
    limits = risk_limits(row, paper=paper)
    max_age = timedelta(seconds=row.max_signal_age_seconds)
    default_stop = row.default_stop_loss_pct if row.default_stop_loss_enabled else None
    if not limits.enforce:
        return TradingContext(
            limits=limits,
            balance=row.paper_starting_balance,
            available_margin=None,
            max_signal_age=max_age,
            default_stop_loss_pct=default_stop,
        )
    balance = row.paper_starting_balance + realized_pnl_total(session, tenant_id)
    return TradingContext(
        limits=limits,
        balance=balance,
        available_margin=balance - margin_in_use(open_positions(session, tenant_id)),
        max_signal_age=max_age,
        default_stop_loss_pct=default_stop,
    )
