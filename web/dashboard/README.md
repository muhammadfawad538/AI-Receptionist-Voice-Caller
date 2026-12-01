# Dispatch Agent — Operator Dashboard

Vite + React + TypeScript. Lets an operator sign in, approve/reject the
HITL gate's pending approvals (docs/adr/0017), and review call history.
No router, no state-management library, no UI framework — three screens
and one shared cookie/CSRF concern didn't earn any of those dependencies.

## Run locally

```
npm install
cp .env.example .env.local   # defaults to http://localhost:8000
npm run dev
```

Needs the API running separately (`uv run uvicorn dispatch.api.main:app
--reload` from the repo root) with `CORS_ALLOWED_ORIGINS` including this
dev server's origin (`http://localhost:5173` by default — see the repo
root's `.env.example`).

## Deploy

Builds to a static `dist/` (`npm run build`) — deployed to Cloudflare
Pages, separately from the API container (see docs/adr/0017 and T6).
