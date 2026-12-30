"""Risk validation and position sizing. Every order must come from build_trade_plan."""

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from app.domain.enums import Side
from app.domain.signals import ParsedSignal

QUANTITY_STEP = Decimal("0.00000001")
HUNDRED = Decimal(100)
# Allowance subtracted from 100/leverage when estimating the liquidation distance.
MAINTENANCE_MARGIN_PCT = Decimal("0.5")
SIZING_RISK = "RISK"
SIZING_FIXED_MARGIN = "FIXED_MARGIN"
# Binance USD-M Futures maximum leverage: a technical bound, applied in every mode.
EXCHANGE_MAX_LEVERAGE = 125


class RiskViolation(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_leverage: int
    default_leverage: int
    risk_per_trade_pct: Decimal
    max_stop_loss_distance_pct: Decimal
    allowed_symbols: frozenset[str] | None = None
    # False = signal-evaluation mode (paper only): every tradeable signal is executed so its
    # quality can be measured. Coherence checks (SL/TP sides, TP order, Binance's leverage
    # range) still apply; liquidation is simulated by the position monitor instead.
    enforce: bool = True
    # RISK: size so a stop loss costs risk_per_trade_pct of the balance.
    # FIXED_MARGIN: put fixed_margin_usdt of margin on every signal (x its leverage), shrunk
    # only when the stop would then cost more than risk_per_trade_pct of the balance.
    sizing_mode: str = "RISK"
    fixed_margin_usdt: Decimal = Decimal("10")


@dataclass(frozen=True, slots=True)
class TradePlan:
    symbol: str
    side: Side
    entry_price: Decimal
    stop_loss: Decimal
    take_profits: tuple[Decimal, ...]
    leverage: int
    quantity: Decimal
    notional: Decimal
    margin: Decimal
    risk_amount: Decimal


def validate_price_levels(signal: ParsedSignal) -> None:
    """Stop loss and every take profit must sit on the correct side of the entry zone."""
    tps = signal.take_profits
    if signal.side is Side.LONG:
        if not signal.stop_loss < signal.entry_low:
            raise RiskViolation("STOP_LOSS_WRONG_SIDE", "LONG stop loss must be below entry")
        if not all(tp > signal.entry_high for tp in tps):
            raise RiskViolation("TAKE_PROFIT_WRONG_SIDE", "LONG take profits must be above entry")
        if any(later <= earlier for earlier, later in zip(tps, tps[1:], strict=False)):
            raise RiskViolation("TAKE_PROFIT_ORDER", "LONG take profits must strictly increase")
    else:
        if not signal.stop_loss > signal.entry_high:
            raise RiskViolation("STOP_LOSS_WRONG_SIDE", "SHORT stop loss must be above entry")
        if not all(tp < signal.entry_low for tp in tps):
            raise RiskViolation("TAKE_PROFIT_WRONG_SIDE", "SHORT take profits must be below entry")
        if any(later >= earlier for earlier, later in zip(tps, tps[1:], strict=False)):
            raise RiskViolation("TAKE_PROFIT_ORDER", "SHORT take profits must strictly decrease")


def approx_liquidation_distance_pct(leverage: int) -> Decimal:
    """Rough isolated-margin liquidation distance from entry, in percent.

    The real figure depends on Binance's maintenance-margin tier. Subtracting a fixed
    allowance errs on the side of rejecting a signal.
    """
    return HUNDRED / leverage - MAINTENANCE_MARGIN_PCT


def build_trade_plan(
    signal: ParsedSignal,
    limits: RiskLimits,
    balance: Decimal,
    available_margin: Decimal | None = None,
    entry_price: Decimal | None = None,
) -> TradePlan:
    """Size a position at entry_price (default: the middle of the signal's zone).

    balance sets the risk budget; available_margin (balance minus margin held by open
    positions) caps the margin. It defaults to the whole balance."""
    if balance <= 0:
        raise RiskViolation("INSUFFICIENT_BALANCE", "account balance must be positive")
    if (
        limits.enforce
        and limits.allowed_symbols is not None
        and signal.symbol not in limits.allowed_symbols
    ):
        raise RiskViolation("SYMBOL_NOT_ALLOWED", f"{signal.symbol} is not on the allow list")

    validate_price_levels(signal)

    leverage = signal.leverage if signal.leverage is not None else limits.default_leverage
    if leverage < 1 or leverage > EXCHANGE_MAX_LEVERAGE:
        raise RiskViolation(
            "LEVERAGE_EXCEEDED",
            f"leverage {leverage}x is outside Binance's 1..{EXCHANGE_MAX_LEVERAGE}x",
        )
    if limits.enforce and leverage > limits.max_leverage:
        raise RiskViolation(
            "LEVERAGE_EXCEEDED", f"leverage {leverage}x is outside 1..{limits.max_leverage}x"
        )

    entry = signal.entry_price if entry_price is None else entry_price
    stop_distance = abs(entry - signal.stop_loss)
    stop_distance_pct = stop_distance / entry * HUNDRED
    if limits.enforce and stop_distance_pct > limits.max_stop_loss_distance_pct:
        raise RiskViolation(
            "STOP_LOSS_TOO_WIDE",
            f"stop is {stop_distance_pct:.2f}% away, limit {limits.max_stop_loss_distance_pct}%",
        )
    liquidation_pct = approx_liquidation_distance_pct(leverage)
    if limits.enforce and stop_distance_pct >= liquidation_pct:
        raise RiskViolation(
            "STOP_BEYOND_LIQUIDATION",
            f"stop is {stop_distance_pct:.2f}% away but {leverage}x liquidates at about "
            f"{liquidation_pct:.2f}%",
        )

    risk_budget = balance * limits.risk_per_trade_pct / HUNDRED
    quantity_by_risk = risk_budget / stop_distance
    if limits.sizing_mode == SIZING_FIXED_MARGIN:
        if limits.fixed_margin_usdt <= 0:
            raise RiskViolation("POSITION_TOO_SMALL", "fixed margin must be positive")
        # The fixed margin, unless the stop would then lose more than the risk budget.
        quantity_by_risk = min(limits.fixed_margin_usdt * leverage / entry, quantity_by_risk)
    if limits.enforce:
        margin_available = balance if available_margin is None else available_margin
        if margin_available <= 0:
            raise RiskViolation("INSUFFICIENT_MARGIN", "no free margin: open positions hold it all")
        quantity_by_margin = margin_available * leverage / entry
        # Capping by available margin can only lower the risk taken, never raise it.
        quantity_by_risk = min(quantity_by_risk, quantity_by_margin)
    # Evaluation mode has no margin cap: every signal gets the same risk budget.
    quantity = quantity_by_risk.quantize(QUANTITY_STEP, rounding=ROUND_DOWN)
    if quantity <= 0:
        raise RiskViolation("POSITION_TOO_SMALL", "position size rounds to zero")

    notional = quantity * entry
    return TradePlan(
        symbol=signal.symbol,
        side=signal.side,
        entry_price=entry,
        stop_loss=signal.stop_loss,
        take_profits=signal.take_profits,
        leverage=leverage,
        quantity=quantity,
        notional=notional,
        margin=notional / leverage,
        risk_amount=quantity * stop_distance,
    )
