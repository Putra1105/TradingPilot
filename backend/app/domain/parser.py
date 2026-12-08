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
_LONG_RE = re.compile(r"\b(?:LONG|BUY)\b")
_SHORT_RE = re.compile(r"\b(?:SHORT|SELL)\b")

_LINE_PREFIX_JUNK = re.compile(r"^[^A-Z0-9]+")
_ENTRY_RE = re.compile(r"^(?:ENTRY(?:\s*(?:ZONE|PRICE|POINT))?|EP)\s*[:=\-]\s*(.*)$")
_STOP_RE = re.compile(r"^(?:SL|STOP[\s_-]*LOSS|STOP)\s*[:=\-]\s*(.*)$")
_TP_RE = re.compile(r"^(?:TP|TAKE[\s_-]*PROFIT|TARGET)S?\s*\d{0,2}\s*[:=\-.)]\s*(.*)$")

# "Leverage: 10x", "Leverage: x38", "Lev: X 20", "Leverage: Cross 10x"
_LEVERAGE_RE = re.compile(
    r"\b(?:LEVERAGE|LEV)\b\s*[:=\-]?\s*(?:CROSS|ISOLATED)?\s*\(?\s*X?\s*(\d+(?:\.\d+)?)\s*X?\b"
)
# "Cross 20x", "Isolated x20". The x is required here so a bare number is never leverage.
_MARGIN_MODE_LEVERAGE_RE = re.compile(
    r"\b(?:CROSS|ISOLATED)\s*\(?\s*(?:X\s*(\d+(?:\.\d+)?)\b|(\d+(?:\.\d+)?)\s*X\b)"
)
_LEVERAGE_KEYWORD_RE = re.compile(r"\b(?:LEVERAGE|LEV)\b")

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
        for match in _SYMBOL_RE.finditer(text)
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
    raw = {m.group(1) for m in _LEVERAGE_RE.finditer(text)}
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


def parse_signal(text: str, *, max_length: int = 4000) -> ParsedSignal:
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
    for raw_line in upper.splitlines():
        line = _LINE_PREFIX_JUNK.sub("", raw_line).strip()
        if match := _ENTRY_RE.match(line):
            entry_lines.append(_numbers(match.group(1), "entry"))
        elif match := _STOP_RE.match(line):
            stop_lines.append(_numbers(match.group(1), "stop loss"))
        elif match := _TP_RE.match(line):
            take_profits.extend(_numbers(match.group(1), "take profit"))

    if not entry_lines or not entry_lines[0]:
        raise SignalParseError("NO_ENTRY", "no numeric entry price")
    if len(entry_lines) > 1:
        raise SignalParseError("MULTIPLE_ENTRIES", "more than one entry line")
    entry_values = entry_lines[0]
    if len(entry_values) > 2:
        raise SignalParseError("AMBIGUOUS_ENTRY", "entry must be one price or a two-price zone")

    if not stop_lines or not stop_lines[0]:
        raise SignalParseError("NO_STOP_LOSS", "no numeric stop loss")
    if len(stop_lines) > 1 or len(stop_lines[0]) > 1:
        raise SignalParseError("AMBIGUOUS_STOP_LOSS", "more than one stop-loss value")

    if not take_profits:
        raise SignalParseError("NO_TAKE_PROFIT", "no numeric take-profit target")
    if len(take_profits) > MAX_TAKE_PROFITS:
        raise SignalParseError("TOO_MANY_TAKE_PROFITS", f"more than {MAX_TAKE_PROFITS} targets")

    return ParsedSignal(
        symbol=symbol,
        side=side,
        entry_low=min(entry_values),
        entry_high=max(entry_values),
        stop_loss=stop_lines[0][0],
        take_profits=tuple(take_profits),
        leverage=leverage,
    )
