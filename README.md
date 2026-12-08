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
    cli.py       admin: add tenants and trusted Telegram chats
  alembic/       migrations
  tests/
docker-compose.yml   postgres 16, redis, migrate, api, worker
```

## Signal flow

1. A listener (Telegram listener **not built yet**) pushes a JSON message onto the Redis
   list `SIGNAL_QUEUE_KEY`. The schema is `app/schemas/messages.py`.
2. The worker drops messages from chats that are not a trusted, enabled `SignalSource` for
   the tenant.
3. A message id already seen is a no-op. The same text again within
   `DUPLICATE_SIGNAL_WINDOW_SECONDS` is rejected as `DUPLICATE_CONTENT`.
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

## Develop without Docker

```powershell
cd backend; python -m venv .venv; .venv\Scripts\pip install -e ".[dev]"
```

```powershell
cd backend; .venv\Scripts\python -m pytest
```

Tests use in-memory SQLite. PostgreSQL 16 is the production database.

## Known gaps

- No Telegram listener yet; the queue contract is ready for one.
- The paper balance is the static `PAPER_STARTING_BALANCE_USDT`. There is no per-tenant
  account or PnL tracking yet.
- The paper adapter fills limit orders instantly at the limit price. There is no price feed,
  and no stop-loss/take-profit exit simulation.
- Tenant resolution comes from a header, with no authentication.
- No Angular frontend yet.
