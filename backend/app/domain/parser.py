"""Parse Telegram signal text into a ParsedSignal.

The parser is deliberately strict: anything it cannot read in exactly one way is
rejected with a reason code rather than guessed at. Supported layout (case-insensitive,
leading emojis or bullets are ignored, one field per line):

    #BTCUSDT LONG
    Entry: 65000 - 65500        (one price or a two-price zone)
    SL: 64000
    TP1: 66000
    TP2: 67000                  (or several targets on one line: "TP: 66000 - 67000")
    Leverage: 10x               (optional; "Cross 10x" / "Isolated 10x" also accepted)

Also read: an entry written as "Entry around 2" / "Add more around $2", and targets listed
one per line under a bare "Target" heading, a hashtag symbol written with a space
("#AGT USDT"), and a stop loss without a colon ("STOPLOSS 4.228").

A signal without a stop loss is rejected
unless the caller passes default_stop_loss_pct; the stop is then placed that far from the
entry and the signal is marked stop_loss_is_default.
"""

import hashlib
import re
from decimal import Decimal

from app.domain.enums import Side
from app.domain.signals import ParsedSignal

MAX_TAKE_PROFITS = 10


class SignalParseError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


_SYMBOL_RE = re.compile(r"(?<![A-Z0-9])[#$]?([A-Z0-9]{1,15})/?USDT(?![A-Z0-9])")
# "#AGT USDT", "#AGT / USDT". The hashtag is required: "100K USDT" in a text is no symbol.
_SPACED_SYMBOL_RE = re.compile(
    r"#(?!(?:LONG|SHORT|BUY|SELL)\b)([A-Z0-9]{1,15})[ \t]*/?[ \t]*USDT(?![A-Z0-9])"
)
_LONG_RE = re.compile(r"\b(?:LONG|BUY)\b")
_SHORT_RE = re.compile(r"\b(?:SHORT|SELL)\b")

_LINE_PREFIX_JUNK = re.compile(r"^[^A-Z0-9]+")
_ENTRY_RE = re.compile(
    r"^(?:ENTRY(?:\s*(?:ZONE|PRICE|POINT))?|EP|(?:(?:BUY|SELL|LONG|SHORT)\s+)?ZONE)\s*[:=\-]\s*(.*)$"
)
_STOP_RE = re.compile(r"^(?:SL|STOP[\s_-]*LOSS|STOP)\s*[:=\-]\s*(.*)$")
# "STOPLOSS 4.228": no colon, but nothing else than one price on the line.
_STOP_BARE_RE = re.compile(r"^(?:SL|STOP[\s_-]*LOSS)\s+(\d+(?:\.\d+)?)$")
_STOP_KEYWORD_RE = re.compile(r"^(?:SL|STOP[\s_-]*LOSS)\b")
_TP_RE = re.compile(r"^(?:TP|TAKE[\s_-]*PROFIT|TARGET)S?\s*\d{0,2}\s*[:=\-.)]\s*(.*)$")
# "Entry around 2", "Add more around $2", "Buy near 2.1". Not the coin: "#NEAR/USDT".
_ENTRY_AROUND_RE = re.compile(
    r"^(?:(?:ADD\s+MORE|ENTRY|ENTER|BUY|SELL|LONG|SHORT)\s+)?(?:AROUND|NEAR)\b(?!\s*/?\s*USDT)\s*[:=\-]?\s*(.*)$"
)
# A bare "Target" / "Targets" / "TP" heading: the prices follow, one per line.
_TP_HEADING_RE = re.compile(r"^(?:TP|TAKE[\s_-]*PROFIT|TARGET)S?\s*[:=\-]?\s*$")
_PRICE_ONLY_RE = re.compile(r"^\d+(?:\.\d+)?$")
# A numbered item under the target heading: "1) 1463.52", "2. 1493.92", "3 - 1524.32".
_NUMBERED_PRICE_RE = re.compile(r"^(\d{1,2})\s*[).:\-]\s*(\d+(?:\.\d+)?)$")
_PRICE_STEP = Decimal("0.0000000001")
HUNDRED = Decimal(100)

# "Leverage: 10x", "Leverage: x38", "Lev: X 20", "Leverage: Cross 10x"
_LEVERAGE_RE = re.compile(
    r"\b(?:LEVERAGE|LEV)\b\s*[:=\-]?\s*(?:CROSS|ISOLATED)?\s*\(?\s*X?\s*(\d+(?:\.\d+)?)\s*X?\b"
)
# "Cross 20x", "Isolated x20". The x is required here so a bare number is never leverage.
_MARGIN_MODE_LEVERAGE_RE = re.compile(
    r"\b(?:CROSS|ISOLATED)\s*\(?\s*(?:X\s*(\d+(?:\.\d+)?)\b|(\d+(?:\.\d+)?)\s*X\b)"
)
_LEVERAGE_KEYWORD_RE = re.compile(r"\b(?:LEVERAGE|LEV)\b")
# "Leverage: Isolated 10x - 75x": a recommended range. The lowest value is used.
_LEVERAGE_RANGE_RE = re.compile(
    r"\b(?:LEVERAGE|LEV)\b[^\n]*?\bX?\s*(\d+)\s*X?\s*-\s*X?\s*(\d+)\s*X\b"
)

_NUMBER_RE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])")
_PERCENT_RE = re.compile(r"\d+(?:\.\d+)?\s*%")
_PARENS_RE = re.compile(r"\(.*?\)")


def normalize_text(text: str) -> str:
    return text.upper().replace("–", "-").replace("—", "-").replace("−", "-")


def content_hash(text: str) -> str:
    """Stable hash used to spot the same signal re-posted under a new message id."""
    canonical = " ".join(normalize_text(text).split())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _numbers(fragment: str, field: str) -> list[Decimal]:
    fragment = _PARENS_RE.sub(" ", fragment)
    fragment = _PERCENT_RE.sub(" ", fragment)
    if re.search(r"\d,\d", fragment):
        raise SignalParseError(
            "AMBIGUOUS_NUMBER", f"{field}: comma in a number (thousands or decimal separator?)"
        )
    if re.search(r"\d[A-Z]", fragment):
        raise SignalParseError("AMBIGUOUS_NUMBER", f"{field}: number with a unit suffix")
    values = [Decimal(match) for match in _NUMBER_RE.findall(fragment)]
    if any(value <= 0 for value in values):
        raise SignalParseError("INVALID_NUMBER", f"{field}: prices must be positive")
    return values


def _parse_symbol(text: str) -> str:
    symbols = {
        f"{match.group(1)}USDT"
        for pattern in (_SYMBOL_RE, _SPACED_SYMBOL_RE)
        for match in pattern.finditer(text)
        if re.search(r"[A-Z]", match.group(1))
    }
    if not symbols:
        raise SignalParseError("NO_SYMBOL", "no USDT-margined symbol found")
    if len(symbols) > 1:
        raise SignalParseError("MULTIPLE_SYMBOLS", f"found {sorted(symbols)}")
    return symbols.pop()


def _parse_side(text: str) -> Side:
    is_long = bool(_LONG_RE.search(text))
    is_short = bool(_SHORT_RE.search(text))
    if is_long and is_short:
        raise SignalParseError("AMBIGUOUS_SIDE", "both long and short keywords present")
    if is_long:
        return Side.LONG
    if is_short:
        return Side.SHORT
    raise SignalParseError("NO_SIDE", "no LONG/SHORT (BUY/SELL) keyword")


def _parse_leverage(text: str) -> int | None:
    raw: set[str] = set()
    for m in _LEVERAGE_RANGE_RE.finditer(text):
        raw.add(str(min(Decimal(m.group(1)), Decimal(m.group(2)))))
    # Read the rest without the range, so its upper bound is never taken as a second value.
    text = _LEVERAGE_RANGE_RE.sub(" ", text)
    raw |= {m.group(1) for m in _LEVERAGE_RE.finditer(text)}
    raw |= {m.group(1) or m.group(2) for m in _MARGIN_MODE_LEVERAGE_RE.finditer(text)}
    if not raw:
        if _LEVERAGE_KEYWORD_RE.search(text):
            # A leverage was given but not understood: never fall back to the default.
            raise SignalParseError("INVALID_LEVERAGE", "leverage present but not readable")
        return None
    if len(raw) > 1:
        raise SignalParseError("AMBIGUOUS_LEVERAGE", f"several leverage values: {sorted(raw)}")
    value = Decimal(raw.pop())
    if value != value.to_integral_value() or value < 1:
        raise SignalParseError("INVALID_LEVERAGE", f"leverage must be a whole number >= 1: {value}")
    return int(value)


def _default_stop(side: Side, entry_low: Decimal, entry_high: Decimal, pct: Decimal) -> Decimal:
    """Stop placed pct % beyond the worst edge of the entry zone."""
    if side == Side.LONG:
        stop = entry_low * (HUNDRED - pct) / HUNDRED
    else:
        stop = entry_high * (HUNDRED + pct) / HUNDRED
    return stop.quantize(_PRICE_STEP).normalize()


def parse_signal(
    text: str, *, max_length: int = 4000, default_stop_loss_pct: Decimal | None = None
) -> ParsedSignal:
    if not text or not text.strip():
        raise SignalParseError("EMPTY", "message is empty")
    if len(text) > max_length:
        raise SignalParseError("TOO_LONG", f"message exceeds {max_length} characters")

    upper = normalize_text(text)
    symbol = _parse_symbol(upper)
    side = _parse_side(upper)
    leverage = _parse_leverage(upper)

    entry_lines: list[list[Decimal]] = []
    stop_lines: list[list[Decimal]] = []
    take_profits: list[Decimal] = []
    in_target_list = False
    unread_stop = False
    for raw_line in upper.splitlines():
        line = _LINE_PREFIX_JUNK.sub("", raw_line).strip()
        if in_target_list:
            if not line:
                continue
            if _PRICE_ONLY_RE.match(line):
                take_profits.extend(_numbers(line, "take profit"))
                continue
            if numbered := _NUMBERED_PRICE_RE.match(line):
                # The item numbers must run 1, 2, 3... so a stray number is never a target.
                if int(numbered.group(1)) != len(take_profits) + 1:
                    raise SignalParseError(
                        "AMBIGUOUS_TAKE_PROFIT", f"target list out of order at: {line}"
                    )
                take_profits.extend(_numbers(numbered.group(2), "take profit"))
                continue
            in_target_list = False
        if (match := _ENTRY_RE.match(line)) or (match := _ENTRY_AROUND_RE.match(line)):
            entry_lines.append(_numbers(match.group(1), "entry"))
        elif match := _STOP_RE.match(line) or _STOP_BARE_RE.match(line):
            stop_lines.append(_numbers(match.group(1), "stop loss"))
        elif _TP_HEADING_RE.match(line):
            in_target_list = True
        elif match := _TP_RE.match(line):
            take_profits.extend(_numbers(match.group(1), "take profit"))
        elif _STOP_KEYWORD_RE.match(line):
            unread_stop = True

    if not entry_lines or not entry_lines[0]:
        raise SignalParseError("NO_ENTRY", "no numeric entry price")
    if len(entry_lines) > 1:
        raise SignalParseError("MULTIPLE_ENTRIES", "more than one entry line")
    entry_values = entry_lines[0]
    if len(entry_values) > 2:
        raise SignalParseError("AMBIGUOUS_ENTRY", "entry must be one price or a two-price zone")

    entry_low, entry_high = min(entry_values), max(entry_values)
    stop_loss_is_default = False
    if not stop_lines:
        # A stop line that cannot be read is never replaced by the default.
        if default_stop_loss_pct is None or unread_stop:
            raise SignalParseError("NO_STOP_LOSS", "no numeric stop loss")
        stop_loss = _default_stop(side, entry_low, entry_high, default_stop_loss_pct)
        stop_loss_is_default = True
    else:
        if not stop_lines[0]:
            raise SignalParseError("NO_STOP_LOSS", "no numeric stop loss")
        if len(stop_lines) > 1 or len(stop_lines[0]) > 1:
            raise SignalParseError("AMBIGUOUS_STOP_LOSS", "more than one stop-loss value")
        stop_loss = stop_lines[0][0]

    if not take_profits:
        raise SignalParseError("NO_TAKE_PROFIT", "no numeric take-profit target")
    if len(take_profits) > MAX_TAKE_PROFITS:
        raise SignalParseError("TOO_MANY_TAKE_PROFITS", f"more than {MAX_TAKE_PROFITS} targets")

    return ParsedSignal(
        symbol=symbol,
        side=side,
        entry_low=entry_low,
        entry_high=entry_high,
        stop_loss=stop_loss,
        take_profits=tuple(take_profits),
        leverage=leverage,
        stop_loss_is_default=stop_loss_is_default,
    )
