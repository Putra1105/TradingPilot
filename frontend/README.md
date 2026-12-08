# TradePilot dashboard

Angular 22 dashboard for TradePilot. The UI is in Indonesian. It is built and served by
Docker: `docker compose up -d --build dashboard`, then open http://localhost:8080. nginx
proxies `/api` to the backend, so the browser talks to one origin.

Node.js is not needed on the host. To compile locally in Docker, run this from this folder:

```powershell
docker run --rm -v "${PWD}:/app" -v tradepilot_frontend_node_modules:/app/node_modules -w /app node:24-alpine sh -c "npm ci && npx ng build"
```

Money and prices arrive from the API as decimal strings. The UI formats them as strings
(`src/app/format.ts`) and never calculates with them. See `docs/adr/0003` for the design.
