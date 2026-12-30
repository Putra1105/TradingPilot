from dataclasses import dataclass
from decimal import Decimal

from app.domain.enums import Side


@dataclass(frozen=True, slots=True)
class ParsedSignal:
    """A structurally valid trading signal. Price levels are not yet risk-checked."""

    symbol: str
    side: Side
    entry_low: Decimal
    entry_high: Decimal
    stop_loss: Decimal
    take_profits: tuple[Decimal, ...]
    leverage: int | None = None
    # True when the signal had no stop loss and the tenant's default % was used instead.
    stop_loss_is_default: bool = False

    @property
    def entry_price(self) -> Decimal:
        """Midpoint of the entry zone (equal to the entry for a single-price signal)."""
        return (self.entry_low + self.entry_high) / 2

    @property
    def near_entry(self) -> Decimal:
        """Edge of the zone the price meets first: the top for a LONG, the bottom for a SHORT."""
        return self.entry_high if self.side is Side.LONG else self.entry_low
