# ADR 0002: Read signals with the user's own Telegram account

Date: 2026-12-08. Status: accepted.

## Context

Signal groups and channels, VIP ones in particular, don't let members add bots. A Bot API
listener could therefore only read chats the user administers. A user-account (MTProto)
client can read every chat the user has joined.

## Decisions

1. **Telethon on the user's account.** It runs as its own process (`app.telegram.listener`,
   Compose profile `telegram`). It reuses the existing Redis queue contract, so the worker
   doesn't change.
2. **Read-only by construction.** The listener only registers event handlers. It never
   sends, joins, reacts or edits. Login is interactive and done by the user. TradePilot
   never stores the login code or 2FA password.
3. **The listener filters, the worker decides.** The listener forwards only messages from
   the tenant's enabled `SignalSource` chats, refreshed from the database periodically.
   The worker still re-checks the source and does all validation, so the listener is not
   trusted with safety decisions.
4. **Edits and deletions are logged, not acted on.** A signal changed after posting is
   ambiguous. The original message has already been processed or rejected on its own merits.
5. **No replay after downtime, plus a maximum age.** Missed messages are not fetched.
   Separately, `MAX_SIGNAL_AGE_SECONDS` rejects old signals at ingestion, and execution
   refuses to open a new order for one. This covers queue backlogs, worker outages and
   exchange-retry delays. An order already PENDING is still reconciled, because it may
   already exist on the exchange.
6. **One account feeds one tenant** (`TELEGRAM_TENANT_ID`). This fits the personal-first
   goal. SaaS will need a listener per connected account, with sessions stored encrypted
   per tenant.

## Consequences

- The session file is a credential with full access to the account. It is git-ignored,
  kept in `backend/.secrets` (mode 700, owned by the service user; see ADR 0005), and set to
  mode 600 where the OS supports it.
- Telegram may limit accounts that look abusive. Read-only use carries little risk, and a
  dedicated second account is recommended.
- The Telethon event wiring is thin and not unit-tested against Telegram. The forwarding
  rules (`SignalForwarder`) are tested.
