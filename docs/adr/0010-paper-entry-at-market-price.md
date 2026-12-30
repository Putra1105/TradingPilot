# ADR 0010: Paper entries fill at the real market price

Date: 2026-12-30. Status: accepted (requested by the owner).

## Context

A paper entry used to fill at once at the middle of the signal's zone, even when the market was
elsewhere. Replaying 76 past signals of one group against Binance candles showed the effect:
17 were already past TP1 when posted, so paper booked profits nobody could have had. The same
signals and exit rule gave a profit with instant fills and a small loss with real entries.

## Decision

1. A paper entry is a LIMIT order at the edge of the zone the price meets first (LONG: the top,
   SHORT: the bottom). It stays SUBMITTED until the position monitor sees a mark price at or
   better than that limit, and fills at that mark price.
2. It is cancelled (`STOP_PASSED`) when the price is at or past the stop loss, and
   (`ENTRY_EXPIRED`) after `PAPER_ENTRY_TIMEOUT_SECONDS` (24 hours). Without a price from
   Binance nothing fills.
3. An entry keeps waiting when TP1 is touched first: groups post signals whose price returns to
   the zone afterwards.
4. Size and risk checks use the limit, the worst price it can fill at. Waiting entries reserve
   their margin.
5. The dashboard lists waiting entries, and the group page counts waiting and unfilled ones.

## Consequences

- Trades closed before this change keep their old, too favourable entry.
- TESTNET and REAL are unchanged: a limit at the middle of the zone, cancelled after
  `TESTNET_ENTRY_TIMEOUT_SECONDS` (1 hour). They fill less often than paper, so paper results
  are still not a forecast of REAL results.
- Exits still fill at the level price without fees or slippage (ADR 0003).
- The price is sampled every few seconds: a wick shorter than that is missed.
