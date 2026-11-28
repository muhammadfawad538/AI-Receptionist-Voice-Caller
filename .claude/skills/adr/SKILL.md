---
name: adr
description: Write an Architecture Decision Record in docs/adr/. Use whenever a significant technical decision is made (stack choice, pattern, data model, provider), or when the user asks to record or explain a decision.
---

# ADR

1. List `docs/adr/` and pick the next number (`NNNN`, zero-padded, starting at 0001).
2. Create `docs/adr/NNNN-kebab-title.md` with this template:

```markdown
# NNNN. <Title>

- Status: Proposed | Accepted | Superseded by NNNN
- Date: YYYY-MM-DD
- Module: M<n>

## Context
What problem forces a decision? Constraints ($0 budget, low-spec PC, latency targets, multi-tenancy).

## Options considered
| Option | Pros | Cons |
|---|---|---|

## Decision
What we chose, in one or two sentences.

## Consequences
Positive, negative, and what would make us revisit this (the trigger to supersede it).

## Interview talking point
One short paragraph the author can say aloud to defend the decision.
```

3. Keep it under one page. When a decision changes, write a new ADR and mark the old one "Superseded by".
