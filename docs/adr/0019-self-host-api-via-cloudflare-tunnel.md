# 0019. Self-host the API via Cloudflare Tunnel (no card-free PaaS survived contact with reality)

- Status: Superseded by 0020 — Hugging Face Spaces' free Docker tier
  turned out to give a stable URL with no card AND no dependency on the
  developer's own (low-spec) machine, which this ADR couldn't offer.
- Date: 2026-12-01
- Module: M9

## Context

0018 switched from Cloud Run to Render specifically because Render didn't
require a card. On actually trying to deploy, Render's dashboard asked
for one anyway, on the Free instance type, with no misconfiguration on
our end. At this point: Cloud Run (0017) needs a card, Render (0018)
needs a card, and the remaining usual options (Fly.io, Railway) were
already ruled out for the same reason in 0017. Genuinely card-free,
always-on cloud hosting for a Dockerized app with long-lived WebSocket
connections has effectively disappeared as free-tier abuse prevention
has tightened industry-wide — this isn't a gap in research, it's the
actual state of the market right now.

Serverless-at-the-edge options (Vercel/Netlify/Cloudflare Workers) were
considered and rejected for a different reason: they don't support the
long-lived, bidirectional WebSocket connection a live voice call needs —
using one would mean redesigning the transport, not just picking a host.

## Options considered

| Option | Card? | Works for this app? |
|---|---|---|
| Cloud Run (0017) | Required | Yes, technically — blocked on the card alone |
| Render (0018) | Required (discovered after the fact) | Yes, technically — blocked on the card alone |
| Vercel/Netlify/Workers | No | No — no long-lived WebSocket support without a transport redesign |
| **Self-host + Cloudflare Tunnel** | No | Yes — exposes the real running process, including its WebSocket, with zero cloud hosting involved |

## Decision

Run the API the same way it's been run and tested all through M9 — on
the developer's own machine — and expose it publicly with Cloudflare's
free **Tunnel** (`cloudflared`), specifically the no-account "quick
tunnel" mode (`cloudflared tunnel --url http://localhost:8000`). That
needs no Cloudflare account, no card, and no domain, and hands back a
real `https://<random>.trycloudflare.com` URL that proxies straight to
the local process, WebSockets included.

The trade-off this decision accepts, not hides: that URL only resolves
while (a) the developer's machine is on, (b) the API process is running,
and (c) that specific tunnel process is running — and a NEW quick tunnel
gets a NEW random URL every time it's restarted. This is explicitly a
demo/portfolio hosting pattern, not a production one.

The dashboard still deploys to Cloudflare Pages (unaffected by any of
this — it never needed a card). Because the API's URL is no longer
stable across sessions, the dashboard's API base URL moves from a
build-time env var to a small **runtime-configurable** value (read from
`localStorage`, with a one-field settings UI, falling back to the
`VITE_API_BASE_URL` build default for local dev) — so the one Cloudflare
Pages deployment keeps working no matter what the current tunnel URL is,
instead of needing a rebuild every time the tunnel restarts.

## Consequences

Positive: genuinely $0, no card anywhere in the entire stack, and this
is arguably a MORE honest demonstration of the real system than a cloud
deploy would have been — the exact same process that passed every
integration test in this project is what a visitor's browser talks to.

Negative: not actually "deployed" in the production sense — no uptime
guarantee, no stable URL, requires the developer's machine to be on.
This has to be stated plainly in the README (T7) and the demo script
(T8), not glossed over.

Revisit trigger: a card becoming available (revert toward 0017/Cloud
Run, which remains the technically best fit), or needing a stable URL
unrelated to the developer's own machine being on.

## Interview talking point

"I hit the same wall twice — every free-tier PaaS that could actually
run a Dockerized WebSocket server wanted a card on file, even ones
documented as card-free. Rather than quietly accept a card I didn't
want to provide, or fake a 'deployment' that wasn't real, I used
Cloudflare Tunnel to expose the actual running process — the exact code
path every integration test exercised — and made the dashboard's API
URL runtime-configurable instead of baked in, so it survives the tunnel
URL changing on every restart. I'd rather ship an honestly-described
self-hosted demo than a cloud deployment I can't actually afford to be
honest about."
