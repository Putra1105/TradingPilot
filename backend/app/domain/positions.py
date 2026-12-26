"""Paper position lifecycle: which stop-loss / take-profit fills a mark price triggers.

Take-profit policy: the position is split equally across all targets (the last target takes
any rounding remainder). Each target hit closes its share; a stop-loss closes everything that
is left. Fills are assumed at the level price itself (no slippage, no fees): see ADR 0003.

Stepped stop (a setting, on by default): every target hit moves the stop of the rest up one
level: to the entry after TP1, to TP1 after TP2, to TP2 after TP3, and so on. A stop hit at
the entry closes as BREAKEVEN, one hit above it as TRAILING_STOP, instead of STOP_LOSS.
"""

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.domain.enums import Side
from app.domain.risk import QUANTITY_STEP, approx_liquidation_distance_pct


class CloseReason(StrEnum):
    TAKE_PROFIT = "TAKE_PROFIT"
    STOP_LOSS = "STOP_LOSS"
    LIQUIDATION = "LIQUIDATION"
    BREAKEVEN = "BREAKEVEN"
    # A stepped stop that sits at an earlier target: the rest closes in profit.
    TRAILING_STOP = "TRAILING_STOP"
    # Closed by hand on the exchange (emergency stop).
    MANUAL_CLOSE = "MANUAL_CLOSE"


@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    side: Side
    entry_price: Decimal
    quantity: Decimal
    remaining_quantity: Decimal
    stop_loss: Decimal
    take_profits: tuple[Decimal, ...]
    take_profits_hit: int
    leverage: int = 1
    step_stop_after_tp: bool = False


@dataclass(frozen=True, slots=True)
class Fill:
    reason: CloseReason
    price: Decimal
    quantity: Decimal
    pnl: Decimal
    target_index: int | None = None  # 0-based take-profit index; None for stop loss


def pnl(side: Side, entry: Decimal, exit_price: Decimal, quantity: Decimal) -> Decimal:
    move = exit_price - entry if side is Side.LONG else entry - exit_price
    return move * quantity


def split_quantity(quantity: Decimal, parts: int) -> list[Decimal]:
    """Equal shares rounded down to the quantity step; the last share takes the remainder."""
    if parts < 1:
        raise ValueError("parts must be >= 1")
    share = (quantity / parts).quantize(QUANTITY_STEP, rounding=ROUND_DOWN)
    shares = [share] * (parts - 1)
    shares.append(quantity - share * (parts - 1))
    return shares


def liquidation_price(side: Side, entry: Decimal, leverage: int) -> Decimal:
    """Estimated isolated-margin liquidation price (same estimate the risk check uses)."""
    distance = approx_liquidation_distance_pct(leverage) / 100
    if side is Side.LONG:
        return entry * (1 - distance)
    return entry * (1 + distance)


def _liquidated_before_stop(snapshot: PositionSnapshot, mark: Decimal) -> Decimal | None:
    """The liquidation price if it sits between entry and stop and the mark reached it.

    Only possible when risk limits were off (evaluation mode); with limits on, the stop is
    always inside the liquidation distance and this never triggers.
    """
    liq = liquidation_price(snapshot.side, snapshot.entry_price, snapshot.leverage)
    if snapshot.side is Side.LONG:
        return liq if liq > snapshot.stop_loss and mark <= liq else None
    return liq if liq < snapshot.stop_loss and mark >= liq else None


def _stop_hit(snapshot: PositionSnapshot, mark: Decimal) -> bool:
    if snapshot.side is Side.LONG:
        return mark <= snapshot.stop_loss
    return mark >= snapshot.stop_loss


def _target_hit(snapshot: PositionSnapshot, target: Decimal, mark: Decimal) -> bool:
    if snapshot.side is Side.LONG:
        return mark >= target
    return mark <= target


def evaluate_mark_price(snapshot: PositionSnapshot, mark: Decimal) -> list[Fill]:
    """Fills triggered by one mark price. Empty when nothing is hit or nothing is left.

    One price cannot be past both the stop and a target, because they sit on opposite sides
    of the entry, so a single sample is never ambiguous.
    """
    remaining = snapshot.remaining_quantity
    if remaining <= 0:
        return []

    liquidated_at = _liquidated_before_stop(snapshot, mark)
    if liquidated_at is not None:
        return [
            Fill(
                reason=CloseReason.LIQUIDATION,
                price=liquidated_at,
                quantity=remaining,
                pnl=pnl(snapshot.side, snapshot.entry_price, liquidated_at, remaining),
            )
        ]

    if _stop_hit(snapshot, mark):
        price = snapshot.stop_loss
        return [
            Fill(
                reason=stop_close_reason(snapshot.side, snapshot.entry_price, price),
                price=price,
                quantity=remaining,
                pnl=pnl(snapshot.side, snapshot.entry_price, price, remaining),
            )
        ]

    targets = snapshot.take_profits
    shares = split_quantity(snapshot.quantity, len(targets))
    fills: list[Fill] = []
    index = snapshot.take_profits_hit
    while index < len(targets) and remaining > 0 and _target_hit(snapshot, targets[index], mark):
        quantity = remaining if index == len(targets) - 1 else min(shares[index], remaining)
        price = targets[index]
        fills.append(
            Fill(
                reason=CloseReason.TAKE_PROFIT,
                price=price,
                quantity=quantity,
                pnl=pnl(snapshot.side, snapshot.entry_price, price, quantity),
                target_index=index,
            )
        )
        remaining -= quantity
        index += 1
    return fills


def stop_close_reason(side: Side, entry: Decimal, stop: Decimal) -> CloseReason:
    """How a hit stop closes the position: at a loss, at the entry, or in profit."""
    result = pnl(side, entry, stop, Decimal(1))
    if result == 0:
        return CloseReason.BREAKEVEN
    return CloseReason.TRAILING_STOP if result > 0 else CloseReason.STOP_LOSS


def stepped_stop(entry: Decimal, targets: tuple[Decimal, ...], targets_hit: int) -> Decimal:
    """The stepped stop after targets_hit (>= 1) targets: the entry, then TP1, TP2, ..."""
    if targets_hit < 1:
        raise ValueError("targets_hit must be >= 1")
    return entry if targets_hit == 1 else targets[targets_hit - 2]


def stop_after_fills(snapshot: PositionSnapshot, fills: list[Fill]) -> Decimal | None:
    """The new stop once these fills are applied, or None when the stop stays where it is.

    It only ever moves in the direction of the profit, never back.
    """
    if not snapshot.step_stop_after_tp:
        return None
    targets_hit = [f for f in fills if f.reason is CloseReason.TAKE_PROFIT]
    if not targets_hit:
        return None
    left = snapshot.remaining_quantity - sum((f.quantity for f in fills), Decimal(0))
    if left <= 0:
        return None
    new_stop = stepped_stop(
        snapshot.entry_price,
        snapshot.take_profits,
        snapshot.take_profits_hit + len(targets_hit),
    )
    improves = pnl(snapshot.side, snapshot.stop_loss, new_stop, Decimal(1)) > 0
    return new_stop if improves else None


def unrealized_pnl(
    side: Side, entry: Decimal, mark: Decimal | None, remaining: Decimal
) -> Decimal | None:
    if mark is None or remaining <= 0:
        return None
    return pnl(side, entry, mark, remaining)


PCT_STEP = Decimal("0.01")


def pnl_pct(value: Decimal | None, base: Decimal) -> Decimal | None:
    """value as a percentage of base, to 0.01 %. None when there is nothing to compare."""
    if value is None or base <= 0:
        return None
    return (value / base * 100).quantize(PCT_STEP, rounding=ROUND_HALF_UP)


def initial_margin(quantity: Decimal, entry_price: Decimal, leverage: int) -> Decimal:
    return quantity * entry_price / leverage
