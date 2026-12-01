# 0018. Revise API deploy target: Render.com instead of Cloud Run

- Status: Superseded by 0019 — Render's free tier turned out to require
  a card too, discovered only when actually trying to deploy. (This ADR
  itself had already correctly superseded only the deploy-target portion
  of 0017; 0017's operator-auth decision is unaffected by any of this and
  still stands.)
- Date: 2026-12-01
- Module: M9

## Context

0017 chose Google Cloud Run for the API container, reasoned on its merits
(genuinely free at this scale, fast cold start, deploys from the same
Docker image CI already builds). What that ADR got wrong: Google Cloud
requires a credit/debit card on file to enable billing on a project at
all — true even though Cloud Run's "Always Free" quota would mean $0
actually charged. The author has no card. That isn't a trade-off to weigh
against Cloud Run's technical merits; it makes Cloud Run unusable,
independent of how good a fit it otherwise is.

## Options considered

| Option | Card required? | Cold start | Notes |
|---|---|---|---|
| Google Cloud Run | Yes, for billing verification | ~2-5s | Ruled out — not a technical trade-off, a hard blocker |
| **Render.com free web service** | No | ~30-60s after 15 min idle | Deploys straight from the Dockerfile; no OIDC/service-account setup needed at all — connects the GitHub repo directly in Render's own dashboard |
| Fly.io | Yes (card on file for usage-based billing) | Low if kept warm | Ruled out, same reason as Cloud Run |
| Railway | Yes, beyond a one-time trial credit | N/A | Not an ongoing free tier |

## Decision

API container deploys to Render.com's free web service tier, built
directly from the existing `Dockerfile` — Render connects to this GitHub
repo and builds/deploys itself; no GitHub Actions deploy job, no
Workload Identity Federation, no stored cloud key of any kind. To keep
"only code that passed CI gets deployed" true anyway, Render's own
auto-deploy-on-push is disabled, and a step at the end of the existing
`ci.yml` (gated on lint/type/test/docker-build all passing) calls
Render's Deploy Hook URL (one secret, stored as a GitHub Actions secret,
not a cloud credential) to trigger the actual deploy.

Cloudflare Pages (frontend) is unaffected by this ADR — it never required
a card, and uses the identical "connect the repo, deploy hook gates it"
pattern for consistency.

The Dockerfile's hardcoded port 8000 still needs to read `$PORT` instead
— Render (like Cloud Run) assigns the container's listening port via that
env var, not a fixed number. This was already going to be necessary for
Cloud Run too; it isn't new work caused by this switch.

## Consequences

Positive: zero cost, zero card, zero stored cloud credentials anywhere in
the pipeline — arguably a cleaner security story than the OIDC approach,
not just a cheaper one. Simpler to set up (two dashboard connections, no
federated identity configuration).

Negative: cold start is now ~30-60s after 15 minutes idle, versus Cloud
Run's ~2-5s — a real, user-visible difference if this is ever demoed live
without warming it first (same operational mitigation as before: hit
`/health/live` before recording, just budget more time for it).

Revisit trigger: if a card ever becomes available, or this needed to
handle real call volume with a latency SLA, Cloud Run (or a paid Render
tier) would be worth revisiting — Render's free tier's cold start is the
one thing that wouldn't survive real production traffic.

## Interview talking point

"I'd planned Cloud Run, but Google requires a card on file to enable
billing even for its free tier, which didn't fit a genuinely zero-cost,
zero-commitment constraint I'd committed to for this project. I switched
to Render, which meant accepting a real trade-off — a much slower cold
start — in exchange for removing that requirement entirely, and I wrote
a new ADR superseding the deploy-target decision rather than silently
changing it, same discipline as every other decision in this project."
