# ADR 0004: Signal-evaluation mode and per-group performance

Date: 2026-12-09. Status: accepted (requested by the user).

## Context

The user subscribes to several free Telegram signal groups and wants to learn which ones are
any good. With risk limits on, many signals were rejected (leverage above the cap, a wide
stop, a stop beyond liquidation). That hides exactly the data needed to judge a group. The
user asked to remove the limits for paper trading and to see each trade's group.

CLAUDE.md says "never bypass risk validation". This mode is an explicit, audited,
paper-only exception that the user requested. It keeps every check that decides whether a
signal is tradeable at all.

## Decisions

1. **Tenant setting `enforce_risk_limits`** (migration 0003). It defaults to on. The user
   turns it off in the dashboard, and the change is audited like every other setting.
   `risk_limits()` forces it back on whenever the app is not in paper mode, so the
   exception cannot carry over to live trading.
2. **What evaluation mode skips:** max leverage, max stop distance, the symbol allow list, the
   stop-beyond-liquidation rejection, and the free-margin cap.
3. **What it keeps:** parsing and ambiguity checks, stop/target on the correct side, target
   order, Binance's 1–125x leverage range, duplicate and stale-signal checks.
4. **Constant risk per signal.** Size = risk % × *starting* balance ÷ stop distance, with no
   margin cap. Every signal risks the same amount, so groups are compared on signal quality,
   not on account drift or margin exhaustion.
5. **Liquidation is simulated, not avoided.** When a stop lies beyond the estimated
   liquidation price (100/leverage − 0.5 %), the position monitor closes the position at
   that price with reason `LIQUIDATION`. A reckless high-leverage signal therefore scores
   as the loss it would really have been.
6. **Group attribution.** Positions and signals carry their source group. The new
   `GET /api/v1/sources/performance` returns, per group: win rate, total PnL, average ROE,
   **average and total R** (R = realized PnL ÷ initial risk, the size-independent measure),
   and close-reason counts (TP / SL / liquidation).
7. **Fair message classification:**
   - *Not a signal:* no symbol, side or entry; duplicates. These are result announcements
     ("Target 4 hit"), locked VIP teasers, chat, forex pairs and re-posts. They do not
     count against the group.
   - *Blocked by limits:* real signals stopped by the trader's own limits, or stale. Not
     the group's fault.
   - *Broken / ambiguous:* real signals the group got wrong. These count against it.
8. **Verdict thresholds** on the dashboard: "Data kurang" under 5 closed trades, "Bagus" at
   average R ≥ +0.2, "Jelek" at ≤ −0.2. These are display-only heuristics.

9. **Fixed-margin sizing (migration 0004).** Tenant setting `position_sizing` takes
   `RISK` (default, as in decision 4) or `FIXED_MARGIN`. With fixed margin, quantity =
   `fixed_margin_usdt` × leverage ÷ entry, capped so the loss at the stop is at most
   `risk_per_trade_pct` of the balance. The size is shrunk, never rejected. Group comparison
   stays fair because it uses R and ROE, which do not depend on size.

10. **Default stop loss (migration 0005).** Some groups post signals with no stop loss.
    These are still rejected (`NO_STOP_LOSS`) unless the tenant turns on
    `default_stop_loss_enabled`. Then the parser places the stop `default_stop_loss_pct` %
    beyond the worst edge of the entry zone (below the low for LONG, above the high for
    SHORT), and the signal is marked `stop_loss_is_default`. The dashboard shows an
    "SL default" badge on such signals and positions, and the PENDING order event records
    the flag. A stop the group did write is always used as written, and a stop line that
    cannot be read is never replaced. The parser also reads an entry written as
    "around 2" / "Add more around $2", and targets listed one per line under a bare
    "Target" heading. Trade-off: results of default-stop trades measure the group's entries
    and targets together with our chosen stop, not the group's own risk call.

## Consequences

- Paper results flatter real trading: no fees, slippage or funding, and fills exactly at the
  levels. The dashboard says so.
- A group needs many closed trades (30 or more) before its numbers mean much.
- Positions are never closed manually or by time, so a signal that hits neither its targets
  nor its stop stays open.
