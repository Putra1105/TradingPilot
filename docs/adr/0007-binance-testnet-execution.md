# ADR 0007: Execution on the Binance USD-M Futures testnet

Status: accepted (2026-12-18)

## Context

The owner wants to move towards real trading. Before that, the bot must prove it handles a
real exchange: tick and lot rounding, minimum notional, rejected orders, entries that do not
fill, and stop-loss / take-profit orders that live on the exchange. The paper adapter cannot
show any of this. Real-money execution is still not approved (CLAUDE.md, Trading Safety).

## Decision

1. **`EXECUTION_MODE=PAPER|TESTNET`** (default PAPER). `PAPER_TRADING_ENABLED=true` and
   `LIVE_TRADING_ENABLED=false` stay mandatory in both modes: the testnet uses fake funds.
2. **Testnet hosts only.** `BINANCE_TESTNET_BASE_URL` must be https and one of
   `demo-fapi.binance.com` (current Binance docs) or `testnet.binancefuture.com`. Settings
   refuses anything else, and `BinanceTestnetAdapter` checks it again on its own. The adapter
   calls only the endpoints in its allowlist. The testnet key comes from `.env`, not from the
   dashboard's read-only mainnet key (ADR 0006).
3. **Entry.** ISOLATED margin, the signal's leverage, one GTC LIMIT order. The price is
   rounded to the tick in the trader's favour (down for LONG, up for SHORT) and the quantity
   down to the step. Below the minimum quantity or notional the order is REJECTED without
   being sent. The client id is the signal's deterministic `client_order_id`, and the adapter
   looks it up before placing, so a retry never places a second order. Timeouts and 5xx
   keep the order PENDING (outcome unknown), as before.
4. **Protection on the exchange.** Once the entry has filled, the position gets one
   `STOP_MARKET closePosition` stop loss and one reduce-only `TAKE_PROFIT_MARKET` per target,
   triggered on the mark price. Since 2025-12-09 Binance accepts these conditional types
   only through the Algo Order API (`/fapi/v1/algoOrder`; `/fapi/v1/order` answers -4120).
   Targets split the position equally (the last takes the remainder). When a share would be
   below the minimum quantity, only the first targets are used.
5. **The monitor syncs with the exchange.** With TESTNET, every monitor pass:
   - updates working entries (a fill opens the position; an entry not filled within
     `TESTNET_ENTRY_TIMEOUT_SECONDS` is cancelled, and any filled part becomes a position);
   - places any protective order that is missing (this also retries a failed placement);
   - turns triggered protective orders into position fills at the executed price and
     quantity read from the order the trigger created;
   - cancels what is left once the position is closed.
   Testnet positions only get their mark price recorded; they are never closed by the
   simulated mark-price fills that paper positions use.
6. **No schema change.** Testnet orders are `orders.exchange = 'binance-testnet'` with
   `is_paper = true` (no real money).

## Consequences

- Between the entry fill and the next monitor pass (`POSITION_POLL_SECONDS`, 3 s by default)
  the position has no stop on the exchange.
- Risk sizing still uses the tenant's paper balance, not the testnet wallet.
- Fees, funding and liquidation on the testnet are not booked into realized PnL.
- Not yet verified against the live testnet: the algo order status values and the error
  code for an unknown `clientAlgoId` (the docs do not list them). Run a few signals on the
  testnet and check the logs before relying on the sync.
- A live adapter, if ever approved, gets its own ADR. It must not be a dashboard toggle.
