# 0017. Operator auth (password + httpOnly JWT + CSRF) and deploy targets (Cloud Run + Cloudflare Pages)

- Status: Accepted, EXCEPT the Cloud Run portion of the deploy-target
  decision — superseded by 0018 (Render.com instead; no credit card
  available). The operator-auth decision and the Cloudflare Pages half of
  this ADR are unaffected and still stand.
- Date: 2026-11-30
- Module: M9

## Context

M9 ships the operator dashboard that finally closes M4's HITL gate: `request_approval`
(src/dispatch/tools/approval.py) can create a pending `Approval` row and read its
status, but nothing in the codebase can write `status`/`decided_by_user_id`/
`decided_at`. Until this module, no emergency dispatch or discount can actually be
approved. That write path needs operator identity attached to it, which means this
is the first module that needs real authentication — `User` (src/dispatch/db/models.py)
currently has no password or session fields at all.

Separately, nothing has ever been deployed. CI builds a Docker image
(`Dockerfile`) but ships it nowhere, and `web/` is a static `call.html` the
`main.py` factory comment already flags for replacement by the Vite/React shell.

Constraints: $0 budget, no GPU/local-model work, low-spec Windows dev machine
(deploy work itself runs in GitHub Actions, not locally), existing infra already on
Neon Postgres + Upstash Redis, and the approval endpoint guards real money
(emergency dispatch, discounts) so its auth has to resist the standard
session-hijack/CSRF/replay failure modes, not just "work in the happy path."

## Options considered

**Operator auth**

| Option | Pros | Cons |
|---|---|---|
| Password + bcrypt + httpOnly JWT cookie + CSRF token | $0, no new external dependency, per-user audit trail on who decided what | Have to implement login/hash/cookie/CSRF correctly ourselves |
| Magic-link email | No password storage | Needs a transactional email provider we haven't wired in anywhere else |
| OAuth via Google | No password storage | Cloud console app registration + consent screen is heavy setup for a demo login |
| Static shared API key / Basic auth | Trivial | No per-operator identity — defeats the point of an approval audit trail |

**API deploy target**

| Option | Pros | Cons |
|---|---|---|
| Google Cloud Run | $0 forever at this scale (2M req/mo, ~240k vCPU-s/mo free), scale-to-zero, deploys straight from the container image CI already builds, supports WebSockets | Cold start (~2-5s) after idle; `min-instances≥1` to avoid it would exceed the free compute-second budget |
| Render.com free web service | Zero-CLI Dockerfile deploy | Spins down after 15 min idle with a much worse (~30-60s) cold start |
| Fly.io | Historically the default for WS-heavy apps | Legacy free allowance mostly gone; usage-based billing needs a card on file |
| Railway | Simple | Free *trial credit* only, not an ongoing free tier |

**Frontend deploy target**

Cloudflare Pages (static Vite/React build, free, no server to manage) vs. Vercel/Netlify
(equivalent free tiers). No meaningful trade-off at this scale; picked Cloudflare Pages
to keep the infra list OSS/free-tier-neutral rather than adding another vendor with its
own account.

## Decision

Operator auth: password + bcrypt hashing, session carried in an `httpOnly` + `Secure`
+ `SameSite=Lax` JWT cookie, paired with a CSRF double-submit token required on every
state-changing request. The approval-decision endpoint does a single conditional
`UPDATE ... WHERE id = ? AND status = 'pending'` and returns 409 on zero rows affected
— no separate version column, since `status` is already the optimistic-lock guard.

Deploy: API container to Google Cloud Run, deployed from GitHub Actions via OIDC
federation (no stored static cloud key); static dashboard build to Cloudflare Pages.
`min-instances` stays at 0 (default) to respect the $0 budget — the demo-recording
cold-start risk is handled operationally (hit `/health/live` to warm it right before
recording), not by paying for standing capacity.

## Consequences

Positive: per-operator audit trail on every approval decision; no new external
dependency for auth; deploy costs $0 at this traffic scale; CI's existing Docker
build is reused as-is, just shipped somewhere now.

Negative: cold start is real and visible on the very first request after idle —
acceptable for a portfolio demo, would not be for a production on-call system.
CSRF/cookie handling is hand-rolled rather than using a framework default, so it
needs its own tests.

Revisit trigger: if this ever needed to handle production call volume with an SLA,
we'd supersede this ADR — likely with `min-instances≥1` (budget allowing) or a
provider with faster cold starts, and probably OAuth once there's a real identity
provider the business already uses.

## Interview talking point

"The approval endpoint is the one write path in the system that can authorize
spending someone's money, so it gets stricter treatment than a typical login: an
httpOnly cookie instead of localStorage so XSS can't exfiltrate the session, a CSRF
token on every mutating call so a forged cross-site request can't ride the cookie,
and a conditional UPDATE so a double-click or two operators racing on the same
approval can't double-apply a decision. For deploy, I picked Cloud Run over Fly or
Render because it's genuinely free forever at this scale with no card risk, and it
deploys straight from the container image our CI already builds — I didn't add a new
artifact format, just a destination for the one we had."
