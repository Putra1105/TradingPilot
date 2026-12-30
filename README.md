# TradePilot

Automated crypto trading from Telegram signals, targeting Binance USD-M Futures.
**Paper trading by default.** Each tenant picks PAPER, TESTNET (fake funds) or REAL (real
money) on the dashboard. REAL stays off until the server allows it and every gate of
[ADR 0008](docs/adr/0008-real-money-mode.md) passes; see "Real-money mode" below.

Agent and contributor rules are in [CLAUDE.md](CLAUDE.md). Architecture decisions are in
[docs/adr](docs/adr).

## Layout

```
backend/
  app/
    core/        settings (safety switches, risk limits)
    domain/      pure logic: parser, risk & sizing, state machine (no I/O)
    exchange/    ExchangeAdapter interface + PaperExchangeAdapter
    db/          SQLAlchemy 2 models, Decimal column type, session
    services/    ingestion (validate + store) and execution (idempotent order placement)
    api/         FastAPI, read-only views, no trading logic
    workers/     signal worker (ingest + execute) and position monitor (SL/TP + PnL)
    telegram/    read-only listener on your own Telegram account (Telethon)
    cli.py       admin: tenants, trusted chats, Telegram login, chat list
  alembic/       migrations
  tests/
frontend/        Angular dashboard, served by nginx (proxies /api to the backend)
deploy/          install.sh (Linux VPS installer), systemd units, nginx sites, admin command
```

## Signal flow

1. The Telegram listener pushes each new text message from a trusted chat onto the Redis
   list `SIGNAL_QUEUE_KEY`. The schema is `app/schemas/messages.py`.
2. The worker drops messages from chats that are not a trusted, enabled `SignalSource` for
   the tenant.
3. A message id already seen is a no-op. The same text again within
   `DUPLICATE_SIGNAL_WINDOW_SECONDS` is rejected as `DUPLICATE_CONTENT`. A signal older than
   `MAX_SIGNAL_AGE_SECONDS` (by Telegram send time) is rejected as `STALE_SIGNAL`, and no new
   order is opened for it at execution time either.
4. The parser is strict. Anything ambiguous is rejected with a reason code, never guessed.
5. Risk checks: stop loss and take profits on the correct side and in order, leverage cap,
   stop-distance cap, and an optional symbol allow list. Size = balance x risk % / stop distance,
   capped by available margin.
6. Execution commits a PENDING order before calling the exchange, using a deterministic
   `client_order_id` (one order per signal), then records SUBMITTED/FILLED. Every state
   change writes a `trade_events` row.
7. A paper entry waits until the real mark price reaches the signal's zone, then fills at that
   price (ADR 0010). It is cancelled when the price is already past the stop, or after
   `PAPER_ENTRY_TIMEOUT_SECONDS` (24 hours). A filled order opens a paper **position**. The
   position monitor polls Binance USD-M
   Futures public mark prices (no API key) every `POSITION_POLL_SECONDS`.
   - The position is split equally across the take-profit targets. Each target hit closes
     its share at the target price.
   - Stepped stop (setting "SL naik bertahap", on by default): TP1 moves the stop to the
     entry, TP2 moves it to TP1, TP3 to TP2, and so on. Applies to new positions.
   - A stop-loss hit closes whatever is left at the stop price.
   - Realized PnL updates the paper balance, which sizes the next trade.

Risk limits (max leverage, risk %, stop distance, signal age, symbol allow list, starting
balance) are per tenant and editable in the dashboard. The `.env` values are only the
defaults used when a tenant's settings are first created. Only technical limits are
enforced. Risky values are allowed, with a warning and a confirmation in the dashboard.
Live trading is not a setting.

**Signal-evaluation mode** (Pengaturan → turn off "Batasan risiko"; paper only, see ADR 0004).
Every tradeable signal is executed so each group's quality shows. Each signal risks the same
risk % of the starting balance. Liquidation is simulated. Broken or ambiguous signals are
still rejected and count against the group on the Performa Grup page.

**Position sizing** (Pengaturan → Ukuran posisi):

- *Risiko %*: the size is chosen so a stop loss costs exactly the risk % of the balance.
- *Margin tetap*: every signal gets the same margin, for example 10 USDT × the signal's
  leverage. If the stop would then lose more than the risk % (shown as "Rugi maksimum per
  trade"), the position is shrunk to that cap. It is never rejected for this reason.

**Signals without a stop loss** (Pengaturan → Sinyal tanpa stop-loss). By default they are
rejected (`NO_STOP_LOSS`). With "Pasang SL default" on, the stop is placed the chosen % from
the entry: below it for LONG, above it for SHORT. Such signals and positions show an
"SL default" badge, so their results can be told apart. A stop the group wrote is always
used as written.

Accepted signal format:

```
#BTCUSDT LONG
Entry: 65000 - 65500
SL: 64000
TP1: 66000
TP2: 67000
Leverage: 10x
```

Also accepted: an entry such as `Add more around $2` or `Entry around 2`, and targets listed
one per line under a bare `Target` heading.

The "ZONE" layout is read too:

```
#ETH/USDT
#LONG
ZONE: 1455.17 - 1411.51
LEVERAGE: ISOLATED 10X - 75X
TARGETS:
1) 1463.52
2) 1493.92
STOPLOSS: 1363.49
```

`ZONE`, `BUY ZONE` or `SELL ZONE` is the entry zone. Numbered targets (`1)`, `1.` or `1 -`)
must run 1, 2, 3... in order, otherwise the signal is rejected. A leverage range such as
`10X - 75X` uses its lowest value, and `MAX_LEVERAGE` still caps it.

## Run on a Linux VPS (no Docker)

Supported: Ubuntu 22.04 / 24.04 or newer, Debian 12 / 13, amd64 or arm64, with at least
1 GB RAM plus swap (2 GB total is needed to build the dashboard). Everything runs as
normal Linux services: PostgreSQL, Redis and nginx from apt, the app as systemd services
under its own `tradepilot` user.

```bash
sudo git clone https://github.com/Putra1105/TradingPilot.git /opt/tradepilot
sudo /opt/tradepilot/deploy/install.sh
```

The installer is safe to run again. It keeps `.env`, the database, the Telegram login and the
dashboard password. It prints your **tenant id**: paste it in the dashboard once.

**Opening the dashboard.** The app has no login of its own, so by default the dashboard only
listens on the server itself. From your computer, open an SSH tunnel and browse
http://localhost:8080:

```bash
ssh -L 8080:127.0.0.1:8080 <user>@<vps-ip>
```

To open it on a domain instead, point the domain's DNS A record at the VPS, then run the
installer with the domain. It adds HTTPS (Let's Encrypt, using your email for expiry notices)
and a username/password prompt in nginx (user `admin`, the password is printed once):

```bash
sudo /opt/tradepilot/deploy/install.sh --domain trade.example.com --email you@example.com
```

`--private` switches back to tunnel-only mode.

**Admin command** (installed as `/usr/local/bin/tradepilot`, run with `sudo`):

| Command | Does |
|---|---|
| `tradepilot status` | State of every service |
| `tradepilot logs [api\|worker\|monitor\|telegram]` | Follow the logs |
| `tradepilot restart` / `stop` / `start` | Control every service |
| `tradepilot config` | Edit `backend/.env`, then restart |
| `tradepilot update` | `git pull` and re-run the installer |
| `tradepilot telegram-login` | Log in to Telegram in the terminal (the dashboard can do it too) |
| `tradepilot telegram-chats` | List your chats with their ids |
| `tradepilot add-source <chat-id> "Name"` | Trust a signal group (uses the tenant in `.env`) |
| `tradepilot tenant-id` | Print the tenant id |
| `tradepilot set-password` | Dashboard login password (needed for REAL) |
| `tradepilot live on\|off\|status` | Allow or forbid REAL (real-money) mode on this server |
| `tradepilot web-password` | New nginx password (domain mode) |

Services: `tradepilot-api` (uvicorn on 127.0.0.1:8000), `tradepilot-worker`,
`tradepilot-monitor`, `tradepilot-telegram`, grouped by `tradepilot.target`. They restart on
failure and start at boot. Files: code and `.venv` in `/opt/tradepilot`, settings in
`/opt/tradepilot/backend/.env` (readable only by root and the service), Telegram session in
`/opt/tradepilot/backend/.secrets/`. Templates are in [deploy/](deploy).

**Dashboard pages**

| Page | Shows |
|---|---|
| Ringkasan | Equity, balance, realized and unrealized PnL, win rate, margin, system status |
| Posisi Berjalan | Open positions with live mark price, PnL, targets hit and audit trail |
| Riwayat Trade | Closed trades with group, PnL, ROE, R and close reason; filter by group |
| Performa Grup | Per Telegram group: win rate, total PnL, average ROE and R, broken signals |
| Sinyal | Every signal, including rejected ones with the reason |
| Pengaturan | Risk limits and trusted Telegram groups, including groups the listener has seen |

API docs: through the tunnel, `ssh -L 8000:127.0.0.1:8000 ...` then http://localhost:8000/docs.
Send the tenant as the `X-Tenant-ID` header.

**Backups.** All trading data is in PostgreSQL:

```bash
sudo -u postgres pg_dump tradepilot | gzip > tradepilot-$(date +%F).sql.gz
```

## Telegram listener (your own account)

The listener signs in as **your Telegram account**, so it can read any group or channel you
have joined, including ones that don't allow bots. It is read-only: it never sends messages,
joins chats or changes your account. Edited and deleted messages are only logged, and
messages posted while it was offline are not replayed.

Everything is done in the dashboard, page **Koneksi**:

1. Create an API id and hash at https://my.telegram.org > *API development tools* and enter
   them in step 1.
2. Enter your phone number (with country code, e.g. `+62812…`), then the login code Telegram
   sends to your app, then your 2FA password if you use one. The listener connects within a
   few seconds and the page shows "Mendengarkan sinyal".
3. Trust the signal groups in Pengaturan, which lists the groups the listener has seen with
   a button to trust each one (or `tradepilot telegram-chats` + `tradepilot add-source`).

The login code and 2FA password go straight to Telegram and are never stored. The API hash
and the resulting session are stored encrypted (see *Credentials* below). The listener
service always runs: without a login it waits, and it reconnects by itself after a login or
logout on the dashboard.

Terminal alternative: put `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` in `.env`
(`sudo tradepilot config`) and run `sudo tradepilot telegram-login`. That session file is
used only while there is no dashboard login.

New trusted chats are picked up within `TELEGRAM_SOURCE_REFRESH_SECONDS`; no restart needed.

If a message doesn't arrive, set `LISTENER_LOG_LEVEL=DEBUG` (`sudo tradepilot config`) and
watch `sudo tradepilot logs telegram`. Every ignored message is then logged with its chat id,
for example `ignored message 55192 from untrusted chat -5464854425`.

To test without waiting for a real signal, trust your own *Saved Messages* chat (its id is
your user id, shown on the Koneksi page) and post a signal there.

**The Telegram session is a full login to your account**, whether stored in the database
or in `backend/.secrets/telegram.session`. Never share it, the database or `.secrets`. To revoke it, end
the session in Telegram: *Settings > Devices*. Using your account through the API is allowed
by Telegram, but heavy automated use can get accounts limited; a second account that joins
the same groups is the safer choice.

## Binance API key

On the Koneksi page you can add a Binance API key to see your **real** USD-M Futures balance
and open positions next to the paper account. In PAPER and TESTNET mode the key is only read
(signed `GET` requests to account, positions, key restrictions). Only in REAL mode is it used
to place and close orders. Paper prices come from the public market data, without a key.

Create the key with *Enable Reading* (and *Enable Futures* only if you will use REAL), never
*Enable Withdrawals*, and restrict it to the server's IP. The key is checked with Binance before it is saved; the page warns when
withdrawals are enabled or the key has no IP restriction.

## Binance testnet (fake funds)

To test the real order flow without real money, set on the server (`sudo tradepilot config`):

```
EXECUTION_MODE=TESTNET
BINANCE_TESTNET_API_KEY=...
BINANCE_TESTNET_API_SECRET=...
```

Create the key on Binance's Futures demo trading (https://demo.binance.com). Then restart the
worker and the monitor (`sudo systemctl restart tradepilot.target`). `/health` shows
`execution_mode`.

What changes:

- The entry is a real LIMIT order on the testnet (ISOLATED, the signal's leverage), rounded
  to the symbol's tick and lot size. An entry that has not filled after
  `TESTNET_ENTRY_TIMEOUT_SECONDS` (1 hour) is cancelled.
- Once it fills, the stop loss and every take profit are placed **on the exchange** (Algo
  Order API), and the monitor reads their real fills back into the position.

Only the testnet hosts are accepted (`demo-fapi.binance.com`, `testnet.binancefuture.com`);
any other URL stops the app at startup. Real-money trading remains impossible. Details and
limits are in `docs/adr/0007-binance-testnet-execution.md`.

## Real-money mode (REAL)

REAL trades with real money on Binance USD-M Futures, with the same order flow as the
testnet. Turning it on takes, in order:

1. `sudo tradepilot set-password`: a dashboard password (asked on the server, never on the
   web). From then on the dashboard asks for it.
2. On Koneksi, a Binance key with *Futures* on and *Withdraw* off (an IP restriction is
   strongly advised; it needs a fixed IP, e.g. a VPS).
3. `sudo tradepilot live on` (asks you to type REAL): the server permission,
   `LIVE_TRADING_ENABLED=true`.
4. On Pengaturan → *Mode eksekusi*: set the REAL limits (margin per trade, daily loss limit,
   max open real positions), choose *Real*, type REAL and your password.

Every real entry is checked again: the server permission, the key, the Binance balance (used
for sizing, risk limits always on) and the three REAL limits. A signal that fails is recorded
as FAILED, nothing is sent. Real positions carry a **REAL** badge and are kept out of the paper
account.

**STOP DARURAT** (sidebar, shown in REAL or while real positions are open): back to PAPER at
once, and within a few seconds the monitor cancels pending entries and protective orders and
closes every exchange position with a market order. `sudo tradepilot live off` stops new real
entries; positions already open stay protected on Binance.

## Credentials

API keys, the Telegram API hash and the Telegram session entered on the dashboard are
encrypted (Fernet) with the key in `backend/.secrets/secrets.key`, created by the installer
(or set `SECRETS_KEY`). Keep that file with your backups: without it the stored credentials
cannot be read and have to be entered again. Responses never contain a secret, only masked
hints, and the audit log (`trade_events`, type `connection`) records connects and logins
without any secret.

## Develop

Tests need only Python 3.12 (they use in-memory SQLite), on Windows or Linux:

```powershell
cd backend; py -3.12 -m venv .venv; .venv\Scripts\pip install -e ".[dev]"
```

```powershell
cd backend; .venv\Scripts\python -m pytest; .venv\Scripts\ruff check app tests alembic
```

To run the whole app on a Windows PC, install Ubuntu in WSL (`wsl --install -d Ubuntu-24.04`),
copy the code to `/opt/tradepilot` inside Ubuntu and run the same `deploy/install.sh`. The
dashboard is then at http://localhost:8080 on Windows too.

## Known gaps

- Entry fills at the mark price once it reaches the signal's zone. Exits fill exactly at the SL/TP level.
  No fees, slippage or funding are applied.
- Prices are polled, so a wick that touches a level and reverses within one poll interval
  is missed. Liquidation is only estimated (risk check `STOP_BEYOND_LIQUIDATION`).
- Single positions cannot be closed from the dashboard (only all of them, with STOP DARURAT).
- Orders filled before migration 0002 have no position record.
- Without a dashboard password (`sudo tradepilot set-password`) the tenant id alone opens
  the dashboard. Set one, and keep the dashboard behind an SSH tunnel or nginx basic auth +
  HTTPS. REAL mode requires the password.
- TESTNET and REAL: no fees or funding in the PnL, and about one poll interval (3 s) without
  a stop on the exchange right after an entry fills. The emergency stop runs on the monitor's
  next pass, not instantly.
