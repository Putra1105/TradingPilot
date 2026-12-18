# ADR 0008: Real-money mode (REAL)

Status: accepted (2026-12-18)

## Context

The owner asked to switch from paper to real trading from the dashboard, and explicitly
approved real-money execution ("Langsung siapkan Real", 2026-12-18). Until now real money was
locked out in three places (CLAUDE.md, the Settings validator and the exchange factory), and
the dashboard had no login: the tenant id alone gave full access. ADR 0007 already provided the
full Binance USD-M Futures order flow on the testnet (limit entry, exchange-side stop loss and
take profits, sync of real fills).

## Decision

1. **Mode per tenant.** `tenant_settings.execution_mode` is `PAPER`, `TESTNET` or `REAL`
   (migration 0008; every existing tenant starts in PAPER). The env `EXECUTION_MODE` is only
   the default for a new tenant and can never be REAL.
2. **REAL uses the same order flow as the testnet** (`BinanceLiveAdapter`, a subclass of
   `BinanceTestnetAdapter`) on `fapi.binance.com` only. Each adapter checks its own host
   allowlist and endpoint allowlist. The key is the tenant's Binance key from the Koneksi page
   (encrypted, ADR 0006).
3. **Gates before REAL can be chosen** (`services/trading_mode.live_readiness`):
   - the server allows it: `LIVE_TRADING_ENABLED=true` (`sudo tradepilot live on`, which asks
     to type REAL). Default false;
   - the tenant has a dashboard password (`sudo tradepilot set-password`, set on the server
     only, scrypt hash);
   - a Binance key is connected, its permissions are readable, Futures is on and **Withdraw is
     off**. No IP restriction is a warning, not a block (a home WSL has no fixed IP).
   Switching to REAL also needs typing `REAL` and the dashboard password again.
4. **Gates before every real order.** The worker resolves the tenant's mode for every signal
   and re-runs the checks above, then reads the Binance futures balance (sizing uses it). If
   anything fails the signal is FAILED with `LIVE_NOT_READY`; nothing is sent. In REAL the risk
   limits are always enforced (evaluation mode is paper only), and three REAL guards apply:
   `live_max_margin_usdt` (default 10), `live_daily_loss_limit_usdt` (default 20, realized PnL
   of real positions today, UTC) and `live_max_open_positions` (default 3). A signal breaking
   one is FAILED (`LIVE_MARGIN_CAP`, `DAILY_LOSS_LIMIT`, `MAX_OPEN_POSITIONS`), never resized.
   `execute_signal` refuses a live adapter without a REAL context (`LiveTradingForbidden`).
5. **Dashboard login.** Once a tenant has a password every API call for it needs a session
   cookie (HttpOnly, SameSite=Strict, random token, hashed in Redis, 12 h). Five wrong
   passwords lock the tenant's login for 15 minutes. Setting a new password ends all
   sessions. A tenant without a password keeps working with the tenant id alone (private
   deployments), but cannot use REAL.
6. **Emergency stop.** `POST /api/v1/trading/emergency-stop` sets the mode to PAPER at once and
   queues a request; the position monitor (not the HTTP handler) then cancels working entries
   and protective orders and closes every exchange position of the tenant (REAL and TESTNET)
   with a reduce-only MARKET order (`MANUAL_CLOSE`). Idempotent client ids.
7. **Leaving REAL.** Switching to PAPER/TESTNET, or `sudo tradepilot live off`, stops new real
   entries only. Open real positions keep being synced and protected by the monitor with the
   tenant's key.
8. **Breakeven on the exchange.** With the rule on (ADR of the breakeven setting), after TP1
   the stop order is cancelled and replaced by one at the entry (`-be` client id); a fill of it
   closes as `BREAKEVEN`.
9. **Separate books.** `positions.is_live` marks real positions. The paper account (balance,
   summary) excludes them; lists show a REAL badge.

## Consequences

- Real money can be lost. The defaults are small and every gate is explicit, but the owner
  is responsible for the limits, the key permissions and watching the account.
- The position monitor polls every few seconds: the emergency stop takes effect on its next
  pass, not instantly. Stop losses and take profits live on Binance, so they work even if the
  server is down; a new entry, a breakeven move or the emergency stop do not.
- Limit entries that do not fill are cancelled after `TESTNET_ENTRY_TIMEOUT_SECONDS` (also used
  for REAL).
- Not done: per-symbol leverage brackets beyond Binance's own rejection, funding fees, partial
  fills of the emergency close (logged, retried by the next stop request), multiple keys per
  tenant, 2FA for the dashboard.
