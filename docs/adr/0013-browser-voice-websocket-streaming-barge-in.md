# 0013. Browser Web Speech API over a WebSocket, with streamed LLM phrasing and client-first barge-in

- Status: Accepted
- Date: 2026-11-29
- Module: M5

## Context

M4's call graph is a sequence of discrete, non-real-time function calls — it was built and tested as `await graph.ainvoke(state)`, with no notion of "a human is live on the line waiting." Nothing in M4 produces spoken-language text either: its nodes emit structured facts (`diagnosis_summary`, `quoted_amount`, `booking_id`), not something meant to be read aloud. M5 has to add both the live transport AND the one missing piece — turning structured facts into a spoken turn — while staying inside the project's hard constraints: **$0 budget, no GPU, low-spec Windows PC**. A voice call also has a real, physically-felt latency budget: gaps over ~300-500ms feel broken, and a caller interrupting the agent is the *normal* case, not an edge case, and has to be handled with the fastest possible response path.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Browser Web Speech API (STT+TTS) + WebSocket + streamed LLM, sentence-chunked** | STT/TTS cost nothing and run in the caller's browser; streaming decouples total response time from time-to-first-spoken-word | Needs a NEW streaming method on the Gateway/provider protocol (M2 deliberately didn't build one); Web Speech API quality/support varies by browser |
| Full response generated non-streamed, spoken as one block | Zero streaming code anywhere | Time-to-first-spoken-word equals full generation time (2-5s) — an obviously worse demo for a project specifically about this latency problem |
| Dedicated streaming speech vendor (Deepgram/Cartesia) over WebRTC | Lower, more consistent latency; word-level streaming | This is the project's own explicit, stated upgrade path, not the starting point — adds vendor dependency/cost scope beyond what's needed to prove the architecture |
| Local STT/TTS (Whisper.cpp, Piper, ...) | $0 in dollars | Directly violates the no-GPU/low-RAM hard constraint — ruled out, not a real option here |

## Decision

Browser Web Speech API for STT/TTS, one FastAPI WebSocket per call driving `build_call_graph` turn-by-turn. A new streaming text-generation method added to the LLM provider protocol/Gateway (`generate_stream`), used by a new "phrase this turn's spoken response" step that takes the current `CallState`'s already-decided facts and phrases them naturally — pure phrasing over already-validated facts, the same "LLM never makes an unvalidated decision" principle as M3's citation-grounded answers. A sentence-boundary buffer sits between the token stream and the WebSocket (the browser's `SpeechSynthesis` API takes whole utterances, not tokens). Every response chunk carries a server-generated `turn_id`. Barge-in is two deliberately decoupled halves: the browser calls `speechSynthesis.cancel()` locally the instant it detects the caller speaking (zero network latency, the fastest possible interruption), and separately sends a `barge_in` WebSocket message so the server cancels its in-flight generation task and the client discards any stale, already-in-flight chunks tagged with an old `turn_id`.

## Consequences

**Positive:** zero server-side audio compute, fitting the $0/no-GPU constraint exactly; the perceived interruption speed is bounded by the browser, not a network round trip; `turn_id` makes the "old chunks vs. new turn" race unambiguous on both sides.

**Negative:** Web Speech API's real-world quality/reliability is weaker and more browser-dependent than a dedicated vendor; this is a browser demo, not a real PSTN phone line — no actual telephony integration.

**Revisit trigger:** moving beyond a portfolio demo toward a real phone-answering product is the trigger to replace Web Speech API with the already-identified upgrade path (Deepgram/Cartesia over WebRTC or LiveKit/Twilio).

## Interview talking point

"Barge-in is the normal case in a voice call, not an edge case, so I split it into two deliberately decoupled halves: the client cancels its own TTS playback the instant it hears the caller start talking, with zero network round trip, and only then tells the server to cancel the in-flight LLM generation — which matters for cost and correctness, but was never on the critical path for what the caller actually perceives. Every response chunk carries a server-generated turn_id specifically so a race between 'a few stale chunks from the interrupted turn' and 'the next turn starting' can't make the agent say something stale."
