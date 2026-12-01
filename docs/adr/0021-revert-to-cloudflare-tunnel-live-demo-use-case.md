# 0021. Revert to Cloudflare Tunnel self-hosting (0019) — the real use case is live-call demos

- Status: Accepted (supersedes 0020; reinstates 0019)
- Date: 2026-12-01
- Module: M9

## Context

0020 moved to Hugging Face Spaces after Cloud Run and Render both turned
out to require a card. Before any code was pushed, HF's own Space-creation
UI showed Docker SDK locked behind a "Paid" badge on this account —
Gradio/Static are free, Docker isn't. That's three platforms in a row
where "free container hosting" had a catch not visible until actually
trying to use it.

Rather than guess at a fourth platform, the actual question got asked
directly: how does this project get shown to anyone, in practice? The
answer: the author is job-hunting, and "show me what you built" happens
**live, in a call** — not as a link a recruiter clicks unsupervised, days
later, with no one around. That changes which trade-off is actually
correct. 0019 rejected self-hosting's downsides (no stable URL, needs the
developer's machine on) as real costs to accept reluctantly. Under the
actual use case, neither is a cost at all: the developer's machine is
already on and attended during a live call, which is the only time the
link needs to resolve.

## Decision

Revert to 0019: self-host the API (same `uvicorn` process already used
and tested all through M9) and expose it for the duration of a call via
Cloudflare Tunnel's free quick-tunnel mode. No further search for an
always-on free host — that search was solving a problem the real use
case doesn't have.

The dashboard's API base URL stays runtime-configurable (the change made
under 0019, still correct here) — before a call, start the API, start
the tunnel, paste the fresh URL into the dashboard's "API URL" setting.
That's the entire deploy ritual.

## Consequences

Positive: zero further deploy-platform search cost, zero card, and the
"limitation" every other option was trying to avoid (not always-on)
isn't actually a limitation for how this project gets shown in practice.
Also a better interview story than a live link would have been: it
demonstrates the engineer understood free-tier hosting's real current
constraints well enough to pick the approach that actually fits, instead
of forcing a mismatched one.

Negative: still true, stated plainly — this doesn't work for someone
clicking a link unsupervised when the developer's machine is off. If
that need ever arises (e.g., a take-home review process expecting an
unattended link), this should be revisited.

## Interview talking point

"I spent real effort trying to find a genuinely free, always-on Docker
host — Cloud Run, Render, and Hugging Face Spaces all turned out to gate
that behind a card or a paid plan. Instead of forcing a workaround, I
asked what I actually needed: most of the time I'm showing this live,
in a call, not sending an unsupervised link. So I self-host it with a
Cloudflare Tunnel for the duration of the conversation — genuinely free,
and arguably a more honest demo, since it's the literal same process
that passed every integration test in the repo, not a separately
configured production copy."
