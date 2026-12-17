# TradePilot dashboard

Angular 22 dashboard for TradePilot. The UI is in Indonesian. On a server,
`deploy/install.sh` builds it (with its own Node.js 24 in `.tools/`) and nginx serves
`dist/frontend/browser`, proxying `/api` to the backend so the browser talks to one origin.

To build by hand you need Node.js 24.15+ (or 22.22+):

```bash
npm ci && npx ng build
```

Money and prices arrive from the API as decimal strings. The UI formats them as strings
(`src/app/format.ts`) and never calculates with them. See `docs/adr/0003` for the design.
