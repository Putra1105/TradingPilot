# ADR 0003: Paper positions, per-tenant settings and the dashboard

Date: 2026-12-08. Status: accepted.

## Context

The user needs to see running trades, trade history and PnL, and to change risk limits such
as max leverage without editing `.env`. Before this change, paper orders filled and then
nothing happened. No position was tracked and no stop loss or take profit ever triggered.

## Decisions

1. **Positions are tracked in the database.** A filled entry order opens a `positions` row.
   Its lifecycle (OPEN, partial take profit as OPEN → OPEN, CLOSED) goes through the same
   `transition()` and `trade_events` audit log as signals and orders.
2. **Take-profit policy: split equally.** Quantity is divided evenly across all targets, and
   the last target takes the rounding remainder. A stop loss closes whatever is left. This
   is a simple, transparent default. Other policies (all at TP1, moving the stop to
   breakeven) would be a tenant setting later. The stop now steps up per target: ADR 0009.
3. **Fills at the level price, no costs.** Exits fill exactly at the SL/TP price, with no
   fees, slippage or funding. This flatters results somewhat, and the dashboard and README
   say so.
4. **Price source: Binance USD-M Futures public mark price** (`/fapi/v1/premiumIndex`),
   behind a `MarketDataProvider` interface. Public data needs no key and gives no account
   access, so paper-only mode is unaffected. Mark price is what Binance uses for
   liquidation, and it is the usual stop trigger.
   Entries follow the market price too since ADR 0010.
5. **A separate position-monitor process** polls every `POSITION_POLL_SECONDS` (default 3).
   One price sample cannot be past both the stop and a target, so a single sample is never
   ambiguous. A wick shorter than one interval can be missed.
6. **Paper balance = starting balance + realized PnL.** Sizing uses this balance for the risk
   budget. Margin is capped by available margin: balance minus the margin held by open
   positions.
7. **New risk rule `STOP_BEYOND_LIQUIDATION`.** A signal is rejected when its stop is at or
   beyond the estimated isolated-margin liquidation distance (100/leverage − 0.5 %). With
   high leverage the position would be liquidated before the stop could protect it.
8. **Risk settings move to the database, per tenant.** `.env` values become the defaults for
   a new tenant. The dashboard edits them through a validated `PUT /api/v1/settings`, and
   every change is audited as a `settings` trade event. Live trading is not a setting, so
   the endpoint rejects unknown fields.
   Only technical bounds are enforced: risk ≤ 100 %, leverage 1–125x (Binance's cap), stop
   distance < 100 %, signal age 10 s–24 h. The trader chooses the style. Risky values
   (risk > 5 %, max leverage > 50x, default leverage > 20x, stop distance > 25 %, signal
   age > 15 min) are allowed. The dashboard shows the consequence and asks for confirmation
   before saving. This replaces an earlier hard 5 % risk cap that the user asked to lift.
9. **Dashboard: Angular 22, served by nginx, which proxies `/api` to the backend.** The
   browser talks to one origin, so no CORS setup is needed. It is in Indonesian, the
   user's language. Money is displayed from decimal strings without float arithmetic. The
   API serialises decimals in fixed-point form.
10. **Dashboard helpers in Redis:** heartbeats from the listener and the monitor, and the
    groups and channels the listener has seen (id, title, time, kept 7 days). These let
    the user trust a group with one click. Trading never depends on them.

## Consequences

- Results are optimistic until fees and slippage are modelled.
- There is still no authentication. The dashboard and API are bound to 127.0.0.1 and must
  stay that way until a login exists.
- Orders filled before migration 0002 have no position record.
