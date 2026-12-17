# ADR 0006: Exchange API key and Telegram login from the dashboard

Status: accepted (2026-12-18)

## Context

Connecting Telegram meant editing `.env` and running `tradepilot telegram-login` in a
terminal, which was the hardest part of the setup for the owner. The owner also wants to
connect a Binance API key now, "prepared for live later". The project rules still forbid
real-money execution without explicit approval.

## Decision

1. **Page "Koneksi"** in the dashboard for both connections.
2. **Telegram login from the web.** API id/hash, phone number, login code and 2FA password
   are entered on the page. The login spans several requests, so the half-finished login
   (Telethon `StringSession` plus `phone_code_hash`) is kept encrypted in Redis for
   `TELEGRAM_LOGIN_TTL_SECONDS` (10 minutes). The finished session is stored encrypted in
   `telegram_accounts`. The code and password are passed to Telegram and never stored or
   logged. Only the tenant in `TELEGRAM_TENANT_ID` can log in, because the server's single
   listener feeds that tenant.
3. **The listener always runs.** It uses the dashboard login, or else the old `.env` +
   session-file login. Without either it waits. `session_version` goes up on every login and
   logout, and the listener reconnects when it changes. It publishes its state
   (`waiting_login`, `connecting`, `listening`, `session_invalid`, `error`) in Redis for the
   page.
4. **Binance key, read-only.** The key is checked against Binance before it is stored.
   `BinanceAccountClient` signs `GET` requests only, and only to a fixed allowlist: server
   time, futures account, position risk, and the key's API restrictions. The page shows the
   real balance and positions and warns when withdrawals are enabled, when there is no IP
   restriction, or when spot trading is enabled.
5. **Encryption at rest.** Fernet, with the key from `SECRETS_KEY` or
   `backend/.secrets/secrets.key` (created by the installer, mode 600). API responses carry
   masked hints only. Connects, disconnects, logins and logouts are audited in `trade_events`
   (`entity_type = "connection"`) without secrets.

## "Prepared for live", and what is deliberately not done

Stored, verified exchange credentials, a signed client and the futures permission check are
the groundwork for live execution. A live `ExchangeAdapter` is **not** written:
`LIVE_TRADING_ENABLED` is still refused by the settings validator and by the exchange
factory. Opening live trading needs its own explicit approval and design: order
placement, idempotency against the exchange, reconciliation, kill switch and limits.

## Consequences

- No terminal is needed to set up Telegram.
- The dashboard now handles a Telegram login and an exchange key, so how it is reached
  matters more. It stays private (SSH tunnel) or behind basic auth + HTTPS. Real
  authentication is still required before any multi-user use.
- Losing `secrets.key` means re-entering the credentials. Replacing it makes the stored
  ones unreadable (the listener reports `error` and the page asks for a new login).
