# TradePilot - Agent Instructions

## Project Overview
TradePilot is a personal-first automated crypto trading
platform, with future SaaS capabilities.

Initial exchange target:
- Binance USD-M Futures

Initial signal source:
- Telegram signal groups

Initial execution mode:
- PAPER TRADING ONLY

## Technology Stack
- Python 3.12+
- FastAPI
- SQLAlchemy 2
- PostgreSQL 16
- Alembic
- Redis
- Angular
- Linux VPS deployment: systemd + nginx (no Docker)

## Architecture Rules

1. Keep API, workers and trading domain separate.
2. Never execute trading logic inside HTTP route handlers.
3. Use Decimal for all financial calculations.
4. Use Pydantic schemas for input validation.
5. Use SQLAlchemy 2 patterns.
6. Use Alembic for database migrations.
7. All tenant-owned data must be tenant-scoped.
8. Make order processing idempotent.
9. Persist trade events for auditability.
10. Keep exchange integration behind an adapter interface.

## Trading Safety

1. PAPER_TRADING_ENABLED must be true.
2. Real-money execution (REAL mode) was approved by the owner on 2026-12-18 and exists only
   behind the gates of docs/adr/0008-real-money-mode.md: LIVE_TRADING_ENABLED=true on the
   server, a dashboard password, a Binance key with Futures on and Withdraw off, the REAL
   guards (margin cap, daily loss limit, max open positions) and an emergency stop.
   LIVE_TRADING_ENABLED stays false by default. Never weaken, skip or bypass these gates.
3. Never add any other real-money path without explicit approval.
4. Never bypass risk validation (REAL always enforces risk limits).
5. Never trust unvalidated Telegram messages.
6. Reject ambiguous signals.
7. Never use float for monetary calculations.
8. Handle duplicate messages and duplicate orders.
9. Validate stop-loss and take-profit direction.
10. Record every execution state transition.

## Development Rules

- Write tests for business logic.
- Prefer small, modular services.
- Avoid unnecessary abstractions.
- Do not introduce microservices prematurely.
- Document important architectural decisions.
- Never modify existing migrations that have been applied.
- Create a new migration for schema changes.
- Do not commit secrets or .env files.

## Definition of Done

A feature is complete when:
- Implementation is functional.
- Validation is implemented.
- Tests pass.
- Failure scenarios are considered.
- Relevant documentation is updated.
