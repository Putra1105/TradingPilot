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
        leverage=20,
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
