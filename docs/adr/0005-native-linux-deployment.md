# ADR 0005: Native Linux deployment instead of Docker

Status: accepted (2026-12-17)

## Context

The app ran with Docker Compose. On the owner's Windows PC, Docker Desktop broke during an
update and took the stack (and its data) with it. The target is now a small Linux VPS, where
Docker adds memory use, another daemon to keep healthy, and a layer the owner does not need.

## Decision

1. **No Docker.** `docker-compose.yml` and the Dockerfiles are removed.
2. **One idempotent installer, `deploy/install.sh`**, for Ubuntu 22.04+ and Debian 12+
   (amd64/arm64). It installs PostgreSQL, Redis and nginx from apt; Python 3.12+ in
   `backend/.venv` (system Python when new enough, otherwise uv-managed Python stored in
   `.tools/`); and Node.js 24 in `.tools/node`, only to build the dashboard (downloaded from
   nodejs.org and checked against its SHA-256 list). It creates the database with a random
   password, `backend/.env`, one tenant, and runs the migrations. Re-running it updates.
3. **systemd services** `tradepilot-api`, `-worker`, `-monitor`, `-telegram`, grouped by
   `tradepilot.target`, run as an unprivileged `tradepilot` user with
   `Restart=always` and sandboxing (`ProtectSystem=strict`, `ProtectHome`, `NoNewPrivileges`,
   ...). The only writable path is `backend/.secrets` (the Telegram session). The listener is
   enabled only after `tradepilot telegram-login`.
4. **The dashboard is private by default.** nginx listens on 127.0.0.1:8080, reached through
   an SSH tunnel, because the app has no login of its own. With `--domain` and `--email`,
   nginx serves it publicly with HTTP basic auth and a Let's Encrypt certificate.
5. **The API listens on 127.0.0.1:8000 only**; PostgreSQL and Redis keep the distro
   defaults (local connections only).
6. **`/usr/local/bin/tradepilot`** wraps the daily tasks: status, logs, config, update,
   Telegram login, trusting groups, web password.
7. Live trading stays impossible: the settings validator, the exchange factory and execution
   still refuse it; nothing in the deployment can switch it on.

## Consequences

- The installer is tested by reading and `bash -n`, not on every distro release; distro
  changes (package names, Python versions) may need small fixes.
- Building the dashboard needs about 2 GB of RAM+swap; the installer warns on smaller VPSs.
- Backups are the owner's job (`pg_dump`, shown in the README).
- Local development no longer needs Docker: tests use SQLite; the full stack runs in WSL
  Ubuntu with the same installer.
