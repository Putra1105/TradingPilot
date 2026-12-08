from dataclasses import replace
from decimal import Decimal

import pytest

from app.domain.enums import Side
from app.domain.positions import (
    CloseReason,
    PositionSnapshot,
    evaluate_mark_price,
    split_quantity,
    unrealized_pnl,
)

D = Decimal

LONG = PositionSnapshot(
    side=Side.LONG,
    entry_price=D("100"),
    quantity=D("10"),
    remaining_quantity=D("10"),
    stop_loss=D("95"),
    take_profits=(D("105"), D("110")),
    take_profits_hit=0,
)
SHORT = replace(LONG, side=Side.SHORT, stop_loss=D("105"), take_profits=(D("95"), D("90")))


def test_split_quantity_sums_exactly() -> None:
    assert split_quantity(D("10"), 3) == [D("3.33333333"), D("3.33333333"), D("3.33333334")]
    assert sum(split_quantity(D("173.01038062"), 5)) == D("173.01038062")
    with pytest.raises(ValueError):
        split_quantity(D("1"), 0)


def test_nothing_happens_between_stop_and_first_target() -> None:
    assert evaluate_mark_price(LONG, D("101")) == []
    assert evaluate_mark_price(SHORT, D("99")) == []


def test_long_first_target_closes_its_share() -> None:
    [fill] = evaluate_mark_price(LONG, D("106"))
    assert fill.reason is CloseReason.TAKE_PROFIT
    assert fill.target_index == 0
    assert fill.price == D("105")  # filled at the level, not the mark
    assert fill.quantity == D("5")
    assert fill.pnl == D("25")


def test_price_past_several_targets_fills_each_in_order() -> None:
    fills = evaluate_mark_price(LONG, D("111"))
    assert [f.target_index for f in fills] == [0, 1]
    assert sum(f.quantity for f in fills) == D("10")
    assert sum(f.pnl for f in fills) == D("25") + D("50")


def test_already_hit_targets_are_skipped() -> None:
    after_tp1 = replace(LONG, remaining_quantity=D("5"), take_profits_hit=1)
    assert evaluate_mark_price(after_tp1, D("107")) == []
    [fill] = evaluate_mark_price(after_tp1, D("110"))
    assert fill.target_index == 1 and fill.quantity == D("5")


def test_long_stop_closes_remainder_at_stop_price() -> None:
    after_tp1 = replace(LONG, remaining_quantity=D("5"), take_profits_hit=1)
    [fill] = evaluate_mark_price(after_tp1, D("94"))
    assert fill.reason is CloseReason.STOP_LOSS
    assert fill.price == D("95")
    assert fill.quantity == D("5")
    assert fill.pnl == D("-25")


def test_short_mirrors_long() -> None:
    [tp] = evaluate_mark_price(SHORT, D("95"))
    assert tp.target_index == 0 and tp.pnl == D("25")
    [sl] = evaluate_mark_price(SHORT, D("105"))
    assert sl.reason is CloseReason.STOP_LOSS and sl.pnl == D("-50")


def test_closed_position_yields_nothing() -> None:
    assert evaluate_mark_price(replace(LONG, remaining_quantity=D("0")), D("50")) == []


def test_unrealized_pnl() -> None:
    assert unrealized_pnl(Side.LONG, D("100"), D("102"), D("10")) == D("20")
    assert unrealized_pnl(Side.SHORT, D("100"), D("102"), D("10")) == D("-20")
    assert unrealized_pnl(Side.LONG, D("100"), None, D("10")) is None


def test_pnl_pct_is_roe_on_margin() -> None:
    from app.domain.positions import initial_margin, pnl_pct

    margin = initial_margin(D("0.08"), D("65250"), 10)  # 522 USDT
    assert margin == D("522")
    assert pnl_pct(D("100"), margin) == D("19.16")  # 100 / 522
    assert pnl_pct(D("-50"), margin) == D("-9.58")
    assert pnl_pct(None, margin) is None
    assert pnl_pct(D("5"), D("0")) is None
