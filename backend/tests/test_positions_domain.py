from dataclasses import replace
from decimal import Decimal

import pytest

from app.domain.enums import Side
from app.domain.positions import (
    CloseReason,
    PositionSnapshot,
    evaluate_mark_price,
    split_quantity,
    stop_after_fills,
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


def test_liquidation_before_a_far_stop() -> None:
    from app.domain.positions import liquidation_price

    # 50x liquidates ~1.5% away (100/50 - 0.5); the stop is 5% away, so liquidation comes first.
    position = replace(LONG, leverage=50)
    liq = liquidation_price(Side.LONG, D("100"), 50)
    assert liq == D("98.5")
    assert evaluate_mark_price(position, D("99")) == []
    [fill] = evaluate_mark_price(position, D("98"))
    assert fill.reason is CloseReason.LIQUIDATION
    assert fill.price == D("98.5") and fill.pnl == D("-15")


def test_short_liquidation_and_safe_leverage() -> None:
    [fill] = evaluate_mark_price(replace(SHORT, leverage=50), D("102"))
    assert fill.reason is CloseReason.LIQUIDATION and fill.price == D("101.5")
    # At 10x the stop (5%) is inside the ~9.5% liquidation distance: a normal stop loss.
    [fill] = evaluate_mark_price(replace(LONG, leverage=10), D("94"))
    assert fill.reason is CloseReason.STOP_LOSS


STEPPED_LONG = replace(LONG, step_stop_after_tp=True)


def test_breakeven_moves_stop_to_entry_after_tp1() -> None:
    fills = evaluate_mark_price(STEPPED_LONG, D("106"))
    assert [f.target_index for f in fills] == [0]
    assert stop_after_fills(STEPPED_LONG, fills) == D("100")


def test_breakeven_off_or_no_target_keeps_the_stop() -> None:
    assert stop_after_fills(LONG, evaluate_mark_price(LONG, D("106"))) is None
    assert stop_after_fills(STEPPED_LONG, evaluate_mark_price(STEPPED_LONG, D("101"))) is None
    # Already at the entry: nothing to move.
    moved = replace(STEPPED_LONG, stop_loss=D("100"), take_profits_hit=1, remaining_quantity=D("5"))
    assert stop_after_fills(moved, evaluate_mark_price(moved, D("106"))) is None


def test_breakeven_not_moved_when_every_target_fills_at_once() -> None:
    fills = evaluate_mark_price(STEPPED_LONG, D("111"))
    assert len(fills) == 2
    assert stop_after_fills(STEPPED_LONG, fills) is None


def test_stop_at_entry_after_tp1_closes_as_breakeven() -> None:
    long_moved = replace(LONG, stop_loss=D("100"), take_profits_hit=1, remaining_quantity=D("5"))
    [fill] = evaluate_mark_price(long_moved, D("99"))
    assert fill.reason is CloseReason.BREAKEVEN and fill.pnl == 0

    short_moved = replace(SHORT, stop_loss=D("100"), take_profits_hit=1, remaining_quantity=D("5"))
    [fill] = evaluate_mark_price(short_moved, D("101"))
    assert fill.reason is CloseReason.BREAKEVEN and fill.pnl == 0


def test_short_breakeven_moves_stop_down_to_entry() -> None:
    short = replace(SHORT, step_stop_after_tp=True)
    fills = evaluate_mark_price(short, D("94"))
    assert stop_after_fills(short, fills) == D("100")


FOUR_TARGETS = replace(
    SHORT, take_profits=(D("98"), D("96"), D("94"), D("92")), step_stop_after_tp=True
)


def test_stop_steps_up_one_level_per_target() -> None:
    """Four targets: 25% each; the stop goes entry -> TP1 -> TP2, and TP4 closes the rest."""
    snapshot = FOUR_TARGETS
    stops = []
    for mark in ("98", "96", "94"):
        fills = evaluate_mark_price(snapshot, D(mark))
        assert [f.quantity for f in fills] == [D("2.5")]
        new_stop = stop_after_fills(snapshot, fills)
        assert new_stop is not None
        stops.append(new_stop)
        snapshot = replace(
            snapshot,
            stop_loss=new_stop,
            take_profits_hit=snapshot.take_profits_hit + 1,
            remaining_quantity=snapshot.remaining_quantity - D("2.5"),
        )
    assert stops == [D("100"), D("98"), D("96")]
    last = evaluate_mark_price(snapshot, D("92"))
    assert [f.quantity for f in last] == [D("2.5")]
    assert stop_after_fills(snapshot, last) is None


def test_two_targets_in_one_price_step_to_the_highest_level() -> None:
    fills = evaluate_mark_price(FOUR_TARGETS, D("95.5"))
    assert len(fills) == 2
    assert stop_after_fills(FOUR_TARGETS, fills) == D("98")


def test_stop_at_an_earlier_target_closes_in_profit() -> None:
    moved = replace(FOUR_TARGETS, stop_loss=D("98"), take_profits_hit=2, remaining_quantity=D("5"))
    [fill] = evaluate_mark_price(moved, D("98.5"))
    assert fill.reason is CloseReason.TRAILING_STOP
    assert fill.price == D("98") and fill.pnl == D("10")


def test_stop_never_moves_back() -> None:
    tighter = replace(FOUR_TARGETS, stop_loss=D("97"))
    assert stop_after_fills(tighter, evaluate_mark_price(tighter, D("96"))) is None
