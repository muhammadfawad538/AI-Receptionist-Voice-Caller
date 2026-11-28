---
name: module-loop
description: Run the teach-first workflow for a project module (Concept → Check questions → Tickets → Staff review). Use when starting or continuing any roadmap module (M0–M9) or when the user says "next module", "start M3", etc.
---

# Module loop

Drive exactly one module of the roadmap in `CLAUDE.md` through four gated steps. Never jump to a later step until the gate is passed. Update the module's status in the `CLAUDE.md` table at every step change.

## Step A — Concept & trade-offs (status 🟡)
Explain, before any code:
1. **The problem this module solves** in the dispatcher, in one paragraph.
2. **Core theory**: how the technique works underneath.
3. **Options compared**: 2–4 realistic alternatives in a table (latency, cost, complexity, failure modes, free-tier fit on a low-spec PC).
4. **Production failure modes**: what breaks in real systems and how we defend against it.
5. **Our decision** and why. Note that an ADR will record it.
6. **Interview angle**: 2–3 sentences the user could say to defend the decision.

Keep it tight: diagrams in ASCII are welcome; no code beyond a few illustrative lines.

## Step B — Check understanding (status 🟠)
Ask 2–3 sharp, scenario-based questions (e.g. "A caller says X while Y is in flight — what happens and why?"). Then **stop and wait**. When the user answers, grade each answer honestly: what was right, what was missing, the correct reasoning. Only move on when the core ideas are understood. Re-explain otherwise.

## Step C — Build (status 🔵)
1. Write an ADR via the `adr` skill for the module's main decision.
2. Break the module into small tickets (each ≤ ~1 hour, independently testable) and list them with acceptance criteria.
3. For each ticket: say which file(s) and why, then either guide the user to write it or pair-program it file by file, explaining structure as you go. Include tests in the same ticket.
4. After each ticket run `uv run ruff check .`, `uv run mypy src`, `uv run pytest` and report the actual results.

## Step D — Staff review (status 🟣 → ✅)
Run the `staff-review` skill on the module's changes. Fix or consciously defer (with a note) every finding. Mark the module ✅ in `CLAUDE.md` and summarize what was learned plus interview talking points. Then propose the next module.
