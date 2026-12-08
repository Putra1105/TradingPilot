# ADR 0001: Initial architecture

Date: 2026-12-08. Status: accepted.

## Context

TradePilot starts as a personal tool, with SaaS as a future goal. The first target is
Binance USD-M Futures, fed by Telegram signal groups, in paper mode only. Money is at stake
later, so correctness and auditability matter more than features.

## Decisions

1. **One backend codebase, two processes.** The FastAPI `api` process and a `worker` process
   share the code but run separately. HTTP handlers only read. Ingestion and execution run
   in the worker. No microservices.
2. **Pure domain layer.** `app/domain` (parser, risk, state machine) has no database, network
   or settings dependencies, so the safety-critical rules are unit-testable in isolation.
3. **Strict parsing.** The parser rejects anything with more than one reading (both sides,
   several symbols, comma-formatted numbers, several entry or stop lines) with a reason code
   stored on the signal.
4. **Decimal end to end.** `DecimalType` maps to `NUMERIC(28,10)` and raises on `float`.
   The API serialises decimals as strings.
5. **Idempotency at three levels.**
   - Unique `(tenant, source, message_id)` per signal.
   - A content-hash duplicate window.
   - Unique `signal_id` and `(tenant, client_order_id)` per order, where `client_order_id`
     is derived from the signal id.
6. **Commit before calling the exchange.** The PENDING order is committed first. A timeout
   (`ExchangeUnavailable`) leaves it PENDING, and the worker resumes ACCEPTED signals with
   the same `client_order_id`, so a retry cannot create a second order.
7. **Explicit state machines plus an audit log.** All status changes go through
   `services.events.transition`, which validates against the transition table and appends
   a `trade_events` row.
8. **Tenant scoping now.** Every owned table has a `tenant_id`, and every service and API
   query filters by it, so SaaS later doesn't need a data migration. Telegram chats must be
   registered per tenant before their messages are considered.
9. **Exchange behind an adapter.** `ExchangeAdapter` is the only exchange contract. Only
   `PaperExchangeAdapter` exists. Paper-only mode is enforced twice: by settings validation
   and by the adapter factory. Execution also refuses any adapter with `is_live = True`.
10. **Redis list queue with a processing list and a dead-letter list.** This is simple and
    sufficient for one worker. Revisit (Redis Streams or a job library) when several workers
    or retries with backoff are needed.

## Consequences

- Adding live trading needs explicit approval, a new adapter, and the removal of two
  deliberate guards. It cannot happen through configuration alone.
- The paper fill model and the balance are simplistic. They are listed under known gaps in
  the README.
