from decimal import Decimal

import pytest

from app.domain.enums import Side
from app.domain.parser import SignalParseError, content_hash, parse_signal
from tests.helpers import VALID_LONG, VALID_SHORT


def test_parses_long_signal_with_zone_and_emoji() -> None:
    signal = parse_signal(VALID_LONG)
    assert signal.symbol == "BTCUSDT"
    assert signal.side is Side.LONG
    assert signal.entry_low == Decimal("65000")
    assert signal.entry_high == Decimal("65500")
    assert signal.entry_price == Decimal("65250")
    assert signal.stop_loss == Decimal("64000")
    assert signal.take_profits == (Decimal("66000"), Decimal("67000"))
    assert signal.leverage == 10


def test_parses_short_with_slash_symbol_and_inline_targets() -> None:
    signal = parse_signal(VALID_SHORT)
    assert signal.symbol == "ETHUSDT"
    assert signal.side is Side.SHORT
    assert signal.entry_low == signal.entry_high == Decimal("3500")
    assert signal.take_profits == (Decimal("3400"), Decimal("3300"), Decimal("3200"))
    assert signal.leverage is None


def test_keeps_decimal_precision() -> None:
    text = "#PEPEUSDT long\nEntry: 0.00001234\nSL: 0.00001100\nTP: 0.00001400"
    signal = parse_signal(text)
    assert signal.entry_low == Decimal("0.00001234")
    assert isinstance(signal.stop_loss, Decimal)


def test_numeric_symbol_prefix_and_cross_leverage() -> None:
    text = "1000PEPEUSDT BUY\nEntry: 0.012\nSL: 0.011\nTP1: 0.013\nCross 20x"
    signal = parse_signal(text)
    assert signal.symbol == "1000PEPEUSDT"
    assert signal.leverage == 20


def test_ignores_percentages_and_parentheses_in_targets() -> None:
    text = "#BTCUSDT LONG\nEntry: 100\nSL: 90\nTP1: 110 (10%)\nTP2: 120 20%"
    assert parse_signal(text).take_profits == (Decimal("110"), Decimal("120"))


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "EMPTY"),
        ("   \n ", "EMPTY"),
        ("LONG\nEntry: 1\nSL: 0.5\nTP: 2", "NO_SYMBOL"),
        ("#BTCUSDT #ETHUSDT LONG\nEntry: 1\nSL: 0.5\nTP: 2", "MULTIPLE_SYMBOLS"),
        ("#BTCUSDT\nEntry: 1\nSL: 0.5\nTP: 2", "NO_SIDE"),
        ("#BTCUSDT LONG or SHORT\nEntry: 1\nSL: 0.5\nTP: 2", "AMBIGUOUS_SIDE"),
        ("#BTCUSDT LONG\nEntry: market\nSL: 0.5\nTP: 2", "NO_ENTRY"),
        ("#BTCUSDT LONG\nSL: 0.5\nTP: 2", "NO_ENTRY"),
        ("#BTCUSDT LONG\nEntry: 1\nEntry: 2\nSL: 0.5\nTP: 3", "MULTIPLE_ENTRIES"),
        ("#BTCUSDT LONG\nEntry: 1 - 2 - 3\nSL: 0.5\nTP: 4", "AMBIGUOUS_ENTRY"),
        ("#BTCUSDT LONG\nEntry: 1\nTP: 2", "NO_STOP_LOSS"),
        ("#BTCUSDT LONG\nEntry: 1\nSL: 0.5 - 0.4\nTP: 2", "AMBIGUOUS_STOP_LOSS"),
        ("#BTCUSDT LONG\nEntry: 1\nSL: 0.5\nSL: 0.4\nTP: 2", "AMBIGUOUS_STOP_LOSS"),
        ("#BTCUSDT LONG\nEntry: 1\nSL: 0.5", "NO_TAKE_PROFIT"),
        ("#BTCUSDT LONG\nEntry: 65,000\nSL: 64000\nTP: 66000", "AMBIGUOUS_NUMBER"),
        ("#BTCUSDT LONG\nEntry: 65k\nSL: 64000\nTP: 66000", "AMBIGUOUS_NUMBER"),
        ("#BTCUSDT LONG\nEntry: 0\nSL: 0.5\nTP: 2", "INVALID_NUMBER"),
        ("#BTCUSDT LONG\nEntry: 1\nSL: 0.5\nTP: 2\nLeverage: 10x\nCross 20x", "AMBIGUOUS_LEVERAGE"),
        ("#BTCUSDT LONG\nEntry: 1\nSL: 0.5\nTP: 2\nLeverage: 2.5x", "INVALID_LEVERAGE"),
    ],
)
def test_rejects_ambiguous_or_incomplete(text: str, code: str) -> None:
    with pytest.raises(SignalParseError) as info:
        parse_signal(text)
    assert info.value.code == code


def test_rejects_too_long() -> None:
    with pytest.raises(SignalParseError) as info:
        parse_signal(VALID_LONG, max_length=10)
    assert info.value.code == "TOO_LONG"


def test_content_hash_ignores_case_and_whitespace() -> None:
    assert content_hash("#btcusdt  long\nEntry: 1") == content_hash("#BTCUSDT LONG Entry: 1")
    assert content_hash("#BTCUSDT LONG") != content_hash("#BTCUSDT SHORT")


# Real format from a second signal group (emoji side, "Target N", leverage "x38").
SOL_SIGNAL = """#SOL/USDT - Long\U0001f7e2

Entry: 59.56
Stop Loss: 58.982

Target 1: 59.74633
Target 2: 60.32583
Target 3: 60.53891
Target 4: 60.97914
Target 5: 60.98743

Leverage: x38
"""


def test_parses_target_list_and_prefixed_leverage() -> None:
    signal = parse_signal(SOL_SIGNAL)
    assert signal.symbol == "SOLUSDT"
    assert signal.side is Side.LONG
    assert signal.entry_low == signal.entry_high == Decimal("59.56")
    assert signal.stop_loss == Decimal("58.982")
    assert signal.take_profits == tuple(
        Decimal(v) for v in ("59.74633", "60.32583", "60.53891", "60.97914", "60.98743")
    )
    assert signal.leverage == 38


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Leverage: x38", 38),
        ("Leverage: X 20", 20),
        ("Leverage: 10x", 10),
        ("Leverage: 10", 10),
        ("Lev: x5", 5),
        ("Leverage: Cross x25", 25),
        ("Cross 20x", 20),
        ("Isolated x15", 15),
    ],
)
def test_leverage_formats(line: str, expected: int) -> None:
    text = f"#BTCUSDT LONG\nEntry: 100\nSL: 90\nTP: 110\n{line}"
    assert parse_signal(text).leverage == expected


@pytest.mark.parametrize("line", ["Leverage: high", "Leverage: cross", "Lev: max"])
def test_unreadable_leverage_is_rejected_not_defaulted(line: str) -> None:
    with pytest.raises(SignalParseError) as info:
        parse_signal(f"#BTCUSDT LONG\nEntry: 100\nSL: 90\nTP: 110\n{line}")
    assert info.value.code == "INVALID_LEVERAGE"


BTW_SIGNAL = """$BTW/USDT

Long
Add more around $2
Leverage 5X

Target
$2.22
$2.26
$2.32
$2.40
$2.70
"""


def test_signal_without_stop_loss_is_rejected_by_default() -> None:
    with pytest.raises(SignalParseError) as exc:
        parse_signal(BTW_SIGNAL)
    assert exc.value.code == "NO_STOP_LOSS"


def test_default_stop_loss_for_long_around_entry_and_target_heading() -> None:
    signal = parse_signal(BTW_SIGNAL, default_stop_loss_pct=Decimal("5"))
    assert signal.symbol == "BTWUSDT"
    assert signal.side is Side.LONG
    assert signal.entry_low == signal.entry_high == Decimal("2")
    assert signal.stop_loss == Decimal("1.9")
    assert signal.stop_loss_is_default is True
    assert signal.take_profits == tuple(
        Decimal(v) for v in ("2.22", "2.26", "2.32", "2.40", "2.70")
    )
    assert signal.leverage == 5


def test_default_stop_loss_for_short_uses_top_of_zone() -> None:
    text = "#ETHUSDT SHORT\nEntry: 100 - 110\nTP: 90"
    signal = parse_signal(text, default_stop_loss_pct=Decimal("10"))
    assert signal.stop_loss == Decimal("121")
    assert signal.stop_loss_is_default is True


def test_given_stop_loss_is_never_replaced() -> None:
    signal = parse_signal(
        "#BTCUSDT LONG\nEntry: 100\nSL: 95\nTP: 110", default_stop_loss_pct=Decimal("1")
    )
    assert signal.stop_loss == Decimal("95")
    assert signal.stop_loss_is_default is False


def test_unreadable_stop_loss_is_not_replaced_by_default() -> None:
    with pytest.raises(SignalParseError) as exc:
        parse_signal(
            "#BTCUSDT LONG\nEntry: 100\nSL: soon\nTP: 110", default_stop_loss_pct=Decimal("5")
        )
    assert exc.value.code == "NO_STOP_LOSS"


def test_target_list_ends_at_the_next_text_line() -> None:
    text = "#BTCUSDT LONG\nEntry: 100\nTargets\n110\n120\nSL: 95\nNot financial advice 2024"
    signal = parse_signal(text)
    assert signal.take_profits == (Decimal("110"), Decimal("120"))
    assert signal.stop_loss == Decimal("95")


# Real format from a VIP group: "ZONE", numbered targets under "TARGETS:", leverage range.
ZONE_NUMBERED_TARGETS = """#ETH/USDT

#LONG

ZONE: 1455.17 - 1411.51
LEVERAGE: ISOLATED 10X - 75X
TARGETS:
1) 1463.52
2) 1493.92
3) 1524.32
4) 1554.72

STOPLOSS: 1363.49
"""


def test_parses_zone_numbered_targets_and_leverage_range() -> None:
    signal = parse_signal(ZONE_NUMBERED_TARGETS)
    assert signal.symbol == "ETHUSDT"
    assert signal.side is Side.LONG
    assert signal.entry_low == Decimal("1411.51")
    assert signal.entry_high == Decimal("1455.17")
    assert signal.stop_loss == Decimal("1363.49")
    assert signal.take_profits == (
        Decimal("1463.52"),
        Decimal("1493.92"),
        Decimal("1524.32"),
        Decimal("1554.72"),
    )
    # A leverage range uses its lowest value.
    assert signal.leverage == 10
    assert signal.stop_loss_is_default is False


def test_leverage_range_written_with_x_prefix() -> None:
    text = ZONE_NUMBERED_TARGETS.replace("ISOLATED 10X - 75X", "CROSS X20 - X50")
    assert parse_signal(text).leverage == 20


def test_numbered_targets_out_of_order_are_rejected() -> None:
    text = ZONE_NUMBERED_TARGETS.replace("2) 1493.92", "3) 1493.92")
    with pytest.raises(SignalParseError) as exc:
        parse_signal(text)
    assert exc.value.code == "AMBIGUOUS_TAKE_PROFIT"


def test_leverage_range_plus_other_leverage_is_ambiguous() -> None:
    text = ZONE_NUMBERED_TARGETS + "\nCross 25x"
    with pytest.raises(SignalParseError) as exc:
        parse_signal(text)
    assert exc.value.code == "AMBIGUOUS_LEVERAGE"


def test_short_buy_zone_variant() -> None:
    text = "#SOL/USDT\n#SHORT\nSELL ZONE: 150 - 155\nTARGETS:\n1. 145\n2. 140\nSTOPLOSS: 160"
    signal = parse_signal(text)
    assert signal.side is Side.SHORT
    assert (signal.entry_low, signal.entry_high) == (Decimal("150"), Decimal("155"))
    assert signal.take_profits == (Decimal("145"), Decimal("140"))


GROUP_SIGNAL = """{symbol}

#SHORT

ENTRY: 5.30
LEVERAGE: ISOLATED 10X - 75X
TARGETS:
1) 5.15
2) 5.00

{stop}"""


def _group_signal(symbol: str = "#ILV/USDT", stop: str = "STOPLOSS: 5.80") -> str:
    return GROUP_SIGNAL.format(symbol=symbol, stop=stop)


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("#AGT USDT ", "AGTUSDT"),
        ("#AGT / USDT", "AGTUSDT"),
        ("#1000RATS USDT", "1000RATSUSDT"),
        ("#NEAR/USDT ", "NEARUSDT"),  # the coin, not the word "near"
        ("#NEAR USDT", "NEARUSDT"),
        ("#NEARUSDT", "NEARUSDT"),
    ],
)
def test_symbol_spellings(symbol: str, expected: str) -> None:
    signal = parse_signal(_group_signal(symbol))
    assert signal.symbol == expected
    assert signal.entry_low == signal.entry_high == Decimal("5.30")
    assert signal.stop_loss == Decimal("5.80")


@pytest.mark.parametrize(
    ("symbol", "code"),
    [
        ("AGT USDT", "NO_SYMBOL"),  # no hashtag
        ("#AGT\nUSDT", "NO_SYMBOL"),
        ("#SHORT USDT", "NO_SYMBOL"),
        ("#AGT USDT #BTC/USDT", "MULTIPLE_SYMBOLS"),
    ],
)
def test_unclear_symbol_is_still_rejected(symbol: str, code: str) -> None:
    with pytest.raises(SignalParseError) as error:
        parse_signal(_group_signal(symbol))
    assert error.value.code == code


def test_amount_in_usdt_is_not_a_second_symbol() -> None:
    assert parse_signal(_group_signal() + "\nWe made $10K USDT").symbol == "ILVUSDT"


def test_stop_loss_without_colon() -> None:
    assert parse_signal(_group_signal(stop="STOPLOSS 5.80")).stop_loss == Decimal("5.80")
    assert parse_signal(_group_signal(stop="SL 5.80")).stop_loss == Decimal("5.80")


@pytest.mark.parametrize("stop", ["STOPLOSS 5.80 or 5.90", "SL 5.80 5.90", "STOPLOSS at 5.80"])
def test_unclear_stop_loss_is_rejected_even_with_a_default(stop: str) -> None:
    with pytest.raises(SignalParseError) as error:
        parse_signal(_group_signal(stop=stop), default_stop_loss_pct=Decimal("5"))
    assert error.value.code == "NO_STOP_LOSS"


def test_garbled_leverage_is_not_guessed() -> None:
    text = _group_signal().replace("10X - 75X", "1P0Z")
    with pytest.raises(SignalParseError) as error:
        parse_signal(text)
    assert error.value.code == "INVALID_LEVERAGE"
