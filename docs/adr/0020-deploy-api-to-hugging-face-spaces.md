# 0020. Deploy the API to Hugging Face Spaces (Docker SDK) instead of self-hosting

- Status: Superseded by 0021 before implementation — Hugging Face's own
  Space-creation UI showed the Docker SDK locked behind a paid plan,
  discovered before any code was pushed to it.
- Date: 2026-12-01
- Module: M9

## Context

0019 accepted self-hosting via Cloudflare Tunnel after both Cloud Run
(0017) and Render (0018) turned out to require a card. That was a real,
workable answer to the card problem, but it has two costs 0019 already
named honestly: no stable URL (a fresh quick tunnel gets a new random
hostname every restart), and the developer's own machine has to be on
and running the API for any of it to work at all — a meaningfully worse
constraint on a genuinely low-spec PC than on a capable one.

Hugging Face Spaces' Docker SDK was reconsidered and turns out to solve
both: it's a real hosting platform (free CPU tier, no card, confirmed by
account signup requiring no payment method), it builds and runs the
EXACT SAME `Dockerfile` already in this repo on Hugging Face's own
infrastructure (not the developer's machine), and it gives a permanent
`https://<user>-<space>.hf.space` URL that doesn't change on restart.

## Options considered

| Option | Card? | Stable URL? | Runs on dev's PC? |
|---|---|---|---|
| Cloud Run (0017) | Required | Yes | No |
| Render (0018) | Required | Yes | No |
| Cloudflare Tunnel self-host (0019) | No | No — changes every restart | Yes — the whole point was it IS the dev's PC |
| **Hugging Face Spaces (Docker)** | No | Yes | No |

## Decision

Deploy the API as a Hugging Face Space using the Docker SDK, built from
this repo's existing `Dockerfile` unchanged. One real wrinkle: HF's
Docker Spaces read their port/SDK configuration from either the Space's
own `README.md` YAML frontmatter or its Settings page (varies by
account/era) — rather than fight that against this repo's actual,
human-facing root `README.md` (which T7 is about to rewrite properly for
the portfolio), the Space gets configured directly through Hugging
Face's own UI/Settings after creation, and code reaches it via a second
git remote (`git remote add space <space-url>`, pushed independently of
`origin`/GitHub) — so the Space's own README, if HF requires one, never
has to collide with this repo's real README.

Cloudflare Pages remains the dashboard's host, unaffected by any of
this — it was never the problem.

## Consequences

Positive: genuinely free, no card, no dependency on the developer's
machine being on, a real stable public URL — strictly better than 0019
on every axis that mattered, once it turned out to exist as an option.

Negative: free-tier Spaces also sleep after inactivity and cold-start on
the next request (same operational mitigation as every other free tier
in this project: warm it before demoing). Introduces a second git remote
to keep in sync, a small but real piece of ongoing deploy friction 0017's
original single-cloud-target plan wouldn't have had.

Revisit trigger: none anticipated — this is the best available option
under the real constraint (no card, low-spec dev machine) found so far.

## Interview talking point

"I went through three deploy targets before landing on one that actually
fit the constraint: Cloud Run and Render both looked card-free until I
tried to actually deploy. Self-hosting via a tunnel solved the card
problem but pushed the hosting burden onto my own low-spec machine.
Hugging Face Spaces' free Docker tier turned out to solve both — I
didn't know it was viable for an arbitrary FastAPI/WebSocket app until I
checked, and I'm glad I kept looking rather than settling for the
self-host workaround."
