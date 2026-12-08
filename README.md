# TradePilot

Automated crypto trading from Telegram signals, targeting Binance USD-M Futures.
**Paper trading only.** The app refuses to start if `LIVE_TRADING_ENABLED` is true or
`PAPER_TRADING_ENABLED` is false, and the exchange factory refuses any live adapter.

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
    workers/     Redis queue consumer that ingests and executes
    telegram/    read-only listener on your own Telegram account (Telethon)
    cli.py       admin: tenants, trusted chats, Telegram login, chat list
  alembic/       migrations
  tests/
docker-compose.yml   postgres 16, redis, migrate, api, worker, telegram-listener (opt-in)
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

Accepted signal format:

```
#BTCUSDT LONG
Entry: 65000 - 65500
SL: 64000
TP1: 66000
TP2: 67000
Leverage: 10x
```

## Run locally (Docker)

```powershell
Copy-Item .env.example .env
```

```powershell
docker compose up --build
```

Create a tenant and trust a chat:

```powershell
docker compose run --rm api python -m app.cli add-tenant "Personal"
```

```powershell
docker compose run --rm api python -m app.cli add-source <tenant-id> <telegram-chat-id> "Group name"
```

API: http://localhost:8000/docs. Send the tenant as the `X-Tenant-ID` header. This is a
placeholder until real authentication exists, and must not be exposed publicly.

## Telegram listener (your own account)

The listener signs in as **your Telegram account**, so it can read any group or channel you
have joined, including ones that don't allow bots. It is read-only: it never sends messages,
joins chats or changes your account. Edited and deleted messages are only logged, and
messages posted while it was offline are not replayed.

1. Create an API id and hash at https://my.telegram.org > *API development tools*, then
   set `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` in `.env`.
2. Log in once. Telethon asks for your phone number, the login code and your 2FA password
   in the terminal. Type them yourself.

   ```powershell
   docker compose run --rm telegram-listener python -m app.cli telegram-login
   ```

3. List your chats to find the signal group's id (channels and supergroups start with `-100`):

   ```powershell
   docker compose run --rm telegram-listener python -m app.cli telegram-chats
   ```

4. Trust the group with `add-source` (see above), and set `TELEGRAM_TENANT_ID` to your tenant id.
5. Start everything, including the listener:

   ```powershell
   docker compose --profile telegram up --build
   ```

New trusted chats are picked up within `TELEGRAM_SOURCE_REFRESH_SECONDS`; no restart needed.

If a message doesn't arrive, set `LISTENER_LOG_LEVEL=DEBUG` and restart the listener. Every
ignored message is then logged with its chat id, for example
`ignored message 55192 from untrusted chat -5464854425`. This is also a quick way to find a
group's id: post in it and read the log.

To test without waiting for a real signal, trust your own *Saved Messages* chat (its id is
your user id, shown by `telegram-login`) and post a signal there.

**The session file `backend/.secrets/telegram.session` is a full login to your account.**
It is git-ignored. Never commit or share it. To revoke it, end the session in Telegram:
*Settings > Devices*. Using your account through the API is allowed by Telegram, but heavy
automated use can get accounts limited; a second account that joins the same groups is the
safer choice.

## Develop without Docker

```powershell
cd backend; python -m venv .venv; .venv\Scripts\pip install -e ".[dev]"
```

```powershell
cd backend; .venv\Scripts\python -m pytest
```

Tests use in-memory SQLite. PostgreSQL 16 is the production database.

## Known gaps

- The paper balance is the static `PAPER_STARTING_BALANCE_USDT`. There is no per-tenant
  account or PnL tracking yet.
- The paper adapter fills limit orders instantly at the limit price. There is no price feed,
  and no stop-loss/take-profit exit simulation.
- Tenant resolution comes from a header, with no authentication.
- No Angular frontend yet.
