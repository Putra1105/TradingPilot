# ADR 0009: Stepped stop after each take profit

Date: 2026-12-26. Status: accepted (chosen by the owner). Replaces the breakeven-only rule.

## Decision

1. The position is still split equally across the targets (4 targets = 25% each).
2. Every target hit moves the stop of the rest up one level: entry after TP1, TP1 after TP2,
   TP2 after TP3, and so on. The last target closes the rest. The stop never moves back.
3. The setting `step_stop_after_tp` is on by default and migration 0009 switches it on for
   existing tenants. It is copied onto a position when it opens, so later changes do not
   affect open trades.
4. A stop hit at the entry closes as `BREAKEVEN`, one hit at an earlier target as
   `TRAILING_STOP`. Every move is a `STOP_MOVED` trade event.
5. On an exchange each level has its own client id (`-sl`, `-be`, `-s2`, `-s3`, ...). Binance
   allows one close-position stop per side, so the old order is cancelled before the new one is
   placed. If Binance refuses the new stop because the price is already past it (-2021), the
   rest is closed with a reduce-only MARKET order, as that stop would have done.

## Consequences

- More trades close at or above the entry, but a pullback to the previous level ends trades
  that could have reached a later target. In a simulation with random entries the choice of
  exit rule made no measurable difference; with an artificial drift in the direction of the
  signal, moving the stop early lowered the average result.
- Between cancelling the old stop and placing the new one the position has no stop on the
  exchange for a moment. Any other failure there is retried on the next monitor pass.
- The entry level ignores fees, so a `BREAKEVEN` close on an exchange loses the fees.
- Moves need the monitor to run. While the server is off, the last placed stop stays.
