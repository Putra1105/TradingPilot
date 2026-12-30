"""Signal-group performance: how good is each Telegram source's signal stream?

R is the result in units of the risk taken (realized PnL / (quantity x |entry - stop|)):
+1R means the trade made what it risked, -1R means a full stop loss. Because R ignores
position size, it compares groups fairly even when sizes differ.
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Order, Position, Signal, SignalSource
from app.domain.enums import OrderStatus, PositionStatus, Side, SignalStatus
from app.domain.positions import initial_margin, pnl_pct, unrealized_pnl

# Messages that are not trade signals: result announcements ("Target 4 hit"), locked VIP
# teasers, chat, forex pairs, and re-posts (duplicates are caught before parsing, so a
# repeated teaser shows up as a duplicate). Counted apart; they don't make a group look worse.
NOT_A_SIGNAL = frozenset({"EMPTY", "NO_SYMBOL", "NO_SIDE", "NO_ENTRY", "DUPLICATE_CONTENT"})
# Real signals blocked by the trader's own risk limits, or by account state: not the group's
# fault. (In signal-evaluation mode these don't happen.)
BLOCKED_BY_LIMITS = frozenset(
    {
        "LEVERAGE_EXCEEDED",
        "STOP_LOSS_TOO_WIDE",
        "STOP_BEYOND_LIQUIDATION",
        "SYMBOL_NOT_ALLOWED",
        "INSUFFICIENT_MARGIN",
        "INSUFFICIENT_BALANCE",
        "POSITION_TOO_SMALL",
        "STALE_SIGNAL",
    }
)
R_STEP = Decimal("0.01")


def initial_risk(position: Position) -> Decimal:
    stop = position.initial_stop_loss or position.stop_loss
    return position.quantity * abs(position.entry_price - stop)


def r_multiple(position: Position) -> Decimal | None:
    risk = initial_risk(position)
    if risk <= 0:
        return None
    return (position.realized_pnl / risk).quantize(R_STEP, rounding=ROUND_HALF_UP)


@dataclass
class SourceStats:
    source_id: uuid.UUID
    name: str
    external_chat_id: str
    enabled: bool
    messages: int = 0
    non_signals: int = 0
    signals: int = 0
    executed: int = 0
    waiting_entries: int = 0
    unfilled_entries: int = 0
    invalid_signals: int = 0
    blocked_by_limits: int = 0
    rejection_reasons: Counter = field(default_factory=Counter)
    open_positions: int = 0
    closed_trades: int = 0
    wins: int = 0
    losses: int = 0
    take_profit_closes: int = 0
    stop_loss_closes: int = 0
    breakeven_closes: int = 0
    trailing_stop_closes: int = 0
    liquidations: int = 0
    realized_pnl: Decimal = Decimal(0)
    unrealized_pnl: Decimal = Decimal(0)
    roe_values: list[Decimal] = field(default_factory=list)
    r_values: list[Decimal] = field(default_factory=list)

    def as_dict(self) -> dict:
        decided = self.wins + self.losses

        def average(values: list[Decimal]) -> Decimal | None:
            if not values:
                return None
            return (sum(values, Decimal(0)) / len(values)).quantize(R_STEP, ROUND_HALF_UP)

        return {
            "source_id": self.source_id,
            "name": self.name,
            "external_chat_id": self.external_chat_id,
            "enabled": self.enabled,
            "messages": self.messages,
            "non_signals": self.non_signals,
            "signals": self.signals,
            "executed": self.executed,
            "waiting_entries": self.waiting_entries,
            "unfilled_entries": self.unfilled_entries,
            "invalid_signals": self.invalid_signals,
            "blocked_by_limits": self.blocked_by_limits,
            "invalid_pct": pnl_pct(Decimal(self.invalid_signals), Decimal(self.signals)),
            "rejection_reasons": dict(self.rejection_reasons.most_common()),
            "open_positions": self.open_positions,
            "closed_trades": self.closed_trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate_pct": pnl_pct(Decimal(self.wins), Decimal(decided)) if decided else None,
            "take_profit_closes": self.take_profit_closes,
            "stop_loss_closes": self.stop_loss_closes,
            "breakeven_closes": self.breakeven_closes,
            "trailing_stop_closes": self.trailing_stop_closes,
            "liquidations": self.liquidations,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl,
            "avg_roe_pct": average(self.roe_values),
            "avg_r": average(self.r_values),
            "total_r": sum(self.r_values, Decimal(0)) if self.r_values else None,
        }


def source_performance(session: Session, tenant_id: uuid.UUID) -> list[dict]:
    sources = {
        s.id: SourceStats(s.id, s.name, s.external_chat_id, s.enabled)
        for s in session.scalars(select(SignalSource).where(SignalSource.tenant_id == tenant_id))
    }

    for source_id, status, reject_code in session.execute(
        select(Signal.source_id, Signal.status, Signal.reject_code).where(
            Signal.tenant_id == tenant_id
        )
    ):
        stats = sources.get(source_id)
        if stats is None:
            continue
        stats.messages += 1
        if reject_code in NOT_A_SIGNAL:
            stats.non_signals += 1
            continue
        stats.signals += 1
        if status == SignalStatus.EXECUTED:
            stats.executed += 1
        if reject_code:
            stats.rejection_reasons[reject_code] += 1
            if reject_code in BLOCKED_BY_LIMITS:
                stats.blocked_by_limits += 1
            elif status == SignalStatus.REJECTED:
                stats.invalid_signals += 1

    for source_id, status in session.execute(
        select(Signal.source_id, Order.status)
        .join(Order, Order.signal_id == Signal.id)
        .where(Order.tenant_id == tenant_id, Order.filled_quantity == 0)
    ):
        stats = sources.get(source_id)
        if stats is None:
            continue
        if status == OrderStatus.SUBMITTED:
            stats.waiting_entries += 1
        elif status == OrderStatus.CANCELLED:
            stats.unfilled_entries += 1

    rows = session.execute(
        select(Position, Signal.source_id)
        .join(Signal, Signal.id == Position.signal_id)
        .where(Position.tenant_id == tenant_id)
    )
    for position, source_id in rows:
        stats = sources.get(source_id)
        if stats is None:
            continue
        stats.realized_pnl += position.realized_pnl
        if position.status == PositionStatus.OPEN:
            stats.open_positions += 1
            stats.unrealized_pnl += unrealized_pnl(
                Side(position.side),
                position.entry_price,
                position.last_mark_price,
                position.remaining_quantity,
            ) or Decimal(0)
            continue
        stats.closed_trades += 1
        if position.realized_pnl > 0:
            stats.wins += 1
        elif position.realized_pnl < 0:
            stats.losses += 1
        if position.close_reason == "TAKE_PROFIT":
            stats.take_profit_closes += 1
        elif position.close_reason == "STOP_LOSS":
            stats.stop_loss_closes += 1
        elif position.close_reason == "BREAKEVEN":
            stats.breakeven_closes += 1
        elif position.close_reason == "TRAILING_STOP":
            stats.trailing_stop_closes += 1
        elif position.close_reason == "LIQUIDATION":
            stats.liquidations += 1
        roe = pnl_pct(
            position.realized_pnl,
            initial_margin(position.quantity, position.entry_price, position.leverage),
        )
        if roe is not None:
            stats.roe_values.append(roe)
        r = r_multiple(position)
        if r is not None:
            stats.r_values.append(r)

    ranked = sorted(sources.values(), key=lambda s: (s.realized_pnl, s.signals), reverse=True)
    return [s.as_dict() for s in ranked]
