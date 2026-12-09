from dataclasses import replace
from decimal import Decimal

import pytest

from app.domain.enums import Side
from app.domain.risk import RiskViolation, build_trade_plan
from app.domain.signals import ParsedSignal
from tests.helpers import BALANCE, LIMITS

D = Decimal

LONG = ParsedSignal(
    symbol="BTCUSDT",
    side=Side.LONG,
    entry_low=D("65000"),
    entry_high=D("65500"),
    stop_loss=D("64000"),
    take_profits=(D("66000"), D("67000")),
    leverage=10,
)
SHORT = ParsedSignal(
    symbol="ETHUSDT",
    side=Side.SHORT,
    entry_low=D("3500"),
    entry_high=D("3500"),
    stop_loss=D("3600"),
    take_profits=(D("3400"), D("3300")),
)


def _code(signal: ParsedSignal, limits=LIMITS, balance=BALANCE) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(RiskViolation) as info:
        build_trade_plan(signal, limits, balance)
    return info.value.code


def test_long_plan_sizes_by_risk() -> None:
    plan = build_trade_plan(LONG, LIMITS, BALANCE)
    # risk 1% of 10000 = 100; stop distance 65250 - 64000 = 1250 -> 0.08 BTC
    assert plan.quantity == D("0.08")
    assert plan.entry_price == D("65250")
    assert plan.risk_amount == D("100")
    assert plan.notional == D("5220")
    assert plan.margin == D("522")
    assert plan.leverage == 10


def test_short_plan_uses_default_leverage() -> None:
    plan = build_trade_plan(SHORT, LIMITS, BALANCE)
    assert plan.leverage == LIMITS.default_leverage
    assert plan.quantity == D("1")  # 100 / (3600 - 3500)


def test_quantity_capped_by_margin_never_increases_risk() -> None:
    tight = replace(
        LONG,
        entry_low=D("100"),
        entry_high=D("100"),
        stop_loss=D("99.99"),
        take_profits=(D("101"),),
        leverage=1,
    )
    plan = build_trade_plan(tight, LIMITS, BALANCE)
    assert plan.quantity == D("100")  # 10000 balance * 1x / 100 entry
    assert plan.margin == BALANCE
    assert plan.risk_amount <= BALANCE * LIMITS.risk_per_trade_pct / 100


def test_quantity_rounds_down() -> None:
    odd = replace(
        LONG,
        entry_low=D("3"),
        entry_high=D("3"),
        stop_loss=D("2.7"),
        take_profits=(D("4"),),
        leverage=5,
    )
    plan = build_trade_plan(odd, LIMITS, BALANCE)
    assert plan.quantity == D("333.33333333")
    assert plan.risk_amount <= D("100")


@pytest.mark.parametrize(
    ("signal", "code"),
    [
        (replace(LONG, stop_loss=D("65100")), "STOP_LOSS_WRONG_SIDE"),
        (replace(LONG, stop_loss=D("65000")), "STOP_LOSS_WRONG_SIDE"),
        (replace(LONG, take_profits=(D("65400"),)), "TAKE_PROFIT_WRONG_SIDE"),
        (replace(LONG, take_profits=(D("67000"), D("66000"))), "TAKE_PROFIT_ORDER"),
        (replace(LONG, take_profits=(D("66000"), D("66000"))), "TAKE_PROFIT_ORDER"),
        (replace(SHORT, stop_loss=D("3400")), "STOP_LOSS_WRONG_SIDE"),
        (replace(SHORT, take_profits=(D("3600"),)), "TAKE_PROFIT_WRONG_SIDE"),
        (replace(SHORT, take_profits=(D("3300"), D("3400"))), "TAKE_PROFIT_ORDER"),
        (replace(LONG, leverage=21), "LEVERAGE_EXCEEDED"),
        (replace(LONG, leverage=0), "LEVERAGE_EXCEEDED"),
        (replace(LONG, stop_loss=D("50000")), "STOP_LOSS_TOO_WIDE"),
    ],
)
def test_rejects_unsafe_signals(signal: ParsedSignal, code: str) -> None:
    assert _code(signal) == code


def test_rejects_symbol_outside_allow_list() -> None:
    limits = replace(LIMITS, allowed_symbols=frozenset({"ETHUSDT"}))
    assert _code(LONG, limits=limits) == "SYMBOL_NOT_ALLOWED"


def test_rejects_non_positive_balance() -> None:
    assert _code(LONG, balance=D("0")) == "INSUFFICIENT_BALANCE"


def test_rejects_position_that_rounds_to_zero() -> None:
    assert _code(LONG, balance=D("0.0000001")) == "POSITION_TOO_SMALL"


def test_rejects_stop_beyond_liquidation() -> None:
    # 38x liquidates about 100/38 - 0.5 = 2.13% from entry; a 3% stop would never be reached.
    signal = replace(
        LONG,
        entry_low=D("100"),
        entry_high=D("100"),
        stop_loss=D("97"),
        take_profits=(D("105"),),
        leverage=38,
    )
    assert _code(signal, limits=replace(LIMITS, max_leverage=40)) == "STOP_BEYOND_LIQUIDATION"


def test_high_leverage_with_tight_stop_is_allowed() -> None:
    # The real SOL signal: 38x, stop 0.97% away, inside the ~2.13% liquidation distance.
    signal = replace(
        LONG,
        symbol="SOLUSDT",
        entry_low=D("59.56"),
        entry_high=D("59.56"),
        stop_loss=D("58.982"),
        take_profits=(D("59.74633"),),
        leverage=38,
    )
    plan = build_trade_plan(signal, replace(LIMITS, max_leverage=40), BALANCE)
    assert plan.leverage == 38
    assert plan.risk_amount <= D("100")


def test_margin_cap_uses_available_margin() -> None:
    # Only 100 USDT free: at 10x that buys at most 1000 USDT of BTC, whatever the risk budget.
    plan = build_trade_plan(LONG, LIMITS, BALANCE, available_margin=D("100"))
    assert plan.margin <= D("100")
    assert plan.quantity == (D("100") * 10 / D("65250")).quantize(
        D("0.00000001"), rounding="ROUND_DOWN"
    )


def test_no_free_margin_is_rejected() -> None:
    with pytest.raises(RiskViolation) as info:
        build_trade_plan(LONG, LIMITS, BALANCE, available_margin=D("0"))
    assert info.value.code == "INSUFFICIENT_MARGIN"


EVAL = replace(LIMITS, enforce=False, allowed_symbols=frozenset({"ETHUSDT"}))


def test_evaluation_mode_skips_policy_limits() -> None:
    """Paper evaluation: high leverage, wide stops, other symbols and no free margin pass."""
    wild = replace(LONG, stop_loss=D("50000"), leverage=100)  # 23% stop at 100x
    plan = build_trade_plan(wild, EVAL, BALANCE, available_margin=D("0"))
    assert plan.leverage == 100
    assert plan.risk_amount <= D("100")  # still sized by the risk budget
    assert plan.quantity == (D("100") / D("15250")).quantize(D("0.00000001"), rounding="ROUND_DOWN")


def test_evaluation_mode_still_rejects_incoherent_signals() -> None:
    with pytest.raises(RiskViolation) as info:
        build_trade_plan(replace(LONG, stop_loss=D("66000")), EVAL, BALANCE)
    assert info.value.code == "STOP_LOSS_WRONG_SIDE"
    with pytest.raises(RiskViolation) as info:
        build_trade_plan(replace(LONG, leverage=200), EVAL, BALANCE)
    assert info.value.code == "LEVERAGE_EXCEEDED"  # beyond Binance's 125x


FIXED = replace(LIMITS, enforce=False, sizing_mode="FIXED_MARGIN", fixed_margin_usdt=D("10"))


def test_fixed_margin_sizing_uses_the_margin() -> None:
    # The real KAS signal: SHORT 0.02722, SL 0.02933, 13x. $10 margin = $130 position.
    kas = ParsedSignal(
        symbol="KASUSDT",
        side=Side.SHORT,
        entry_low=D("0.02722"),
        entry_high=D("0.02722"),
        stop_loss=D("0.02933"),
        take_profits=(D("0.0261"),),
        leverage=13,
    )
    plan = build_trade_plan(kas, FIXED, BALANCE)
    assert plan.margin <= D("10") and plan.margin > D("9.99")
    assert plan.notional <= D("130")
    assert plan.risk_amount < D("100")  # stop costs ~10 USDT, well under 1% of 10000


def test_fixed_margin_is_shrunk_when_the_stop_would_lose_too_much() -> None:
    # $1000 margin at 10x on BTC = 0.153 BTC; the 1250 stop would lose ~191 > 100 (1%).
    big = replace(FIXED, fixed_margin_usdt=D("1000"))
    plan = build_trade_plan(LONG, big, BALANCE)
    assert plan.quantity == D("0.08")  # capped to the 100 USDT maximum loss
    assert plan.risk_amount == D("100")
    assert plan.margin < D("1000")


def test_risk_sizing_is_unchanged_by_the_fixed_margin_value() -> None:
    plan = build_trade_plan(LONG, replace(LIMITS, fixed_margin_usdt=D("1")), BALANCE)
    assert plan.quantity == D("0.08")
