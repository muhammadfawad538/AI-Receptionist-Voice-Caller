"""Shared implementation for any provider speaking the OpenAI chat-
completions wire format (`groq.py`'s own docstring flagged this exact
moment: Groq's API already IS this shape, and was left unabstracted only
because there was a single such provider — see docs/adr/0008 on not
building ahead of need). Adding OpenAI itself as a second provider
(docs/adr/0023) is that need arriving, so the shared request/response
handling moves here once, and each concrete provider (`groq.py`,
`openai.py`) becomes a two-line subclass naming its own `name`/`_api_url`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
from pydantic import BaseModel, ValidationError

from dispatch.llm.providers._http import post_json_or_raise, stream_lines_or_raise
from dispatch.llm.types import (
    GenerationUsage,
    Message,
    StructuredGenerationResult,
    StructuredOutputValidationError,
)

_SSE_DATA_PREFIX = "data: "
_SSE_DONE_SENTINEL = "[DONE]"


class OpenAICompatibleProvider:
    """Implements the `LLMProvider`/`StreamingLLMProvider` Protocols
    structurally — no inheritance from them, just the right shape (see
    protocol.py). A subclass sets `name` and `_api_url` as class
    attributes; everything else (request building, response parsing,
    error translation) is identical across every provider using this
    wire format.
    """

    name: str
    _api_url: str

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        request_timeout_seconds: float = 20.0,
    ) -> None:
        self._api_key = api_key
        # An injectable client is what makes this testable without a real
        # network call: tests pass one built on httpx.MockTransport. When
        # we build our own, it MUST carry an explicit timeout — httpx's own
        # default is 5s, which a real LLM completion can legitimately
        # exceed (confirmed live: Gemini alone needed longer than that
        # under real demand, while this same bug was invisible for Groq
        # because its responses happened to be fast).
        self._client = client or httpx.AsyncClient(timeout=request_timeout_seconds)

    async def generate_structured[T: BaseModel](
        self,
        *,
        messages: list[Message],
        response_model: type[T],
        model: str,
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[T]:
        payload: dict[str, object] = {
            "model": model,
            "messages": [{"role": m.role.value, "content": m.content} for m in messages],
            # JSON mode guarantees syntactically valid JSON back — it does
            # NOT guarantee our specific schema, which is exactly why the
            # prompt itself spells out the required shape (see
            # prompts/classify_call_intent/v1.txt) and why we still
            # validate with Pydantic below rather than trusting this alone.
            "response_format": {"type": "json_object"},
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        body = await post_json_or_raise(
            self.name,
            lambda: self._client.post(
                self._api_url,
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
            ),
        )

        raw_content = _extract_message_content(body)
        try:
            parsed = response_model.model_validate(json.loads(raw_content))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise StructuredOutputValidationError(raw_content, str(exc)) from exc

        return StructuredGenerationResult(
            data=parsed,
            provider=self.name,
            model=model,
            usage=_extract_usage(body),
        )

    async def generate_stream(
        self,
        *,
        messages: list[Message],
        model: str,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Yields plain-text deltas as this wire format's chat-completions
        endpoint produces them (`"stream": true`, OpenAI-compatible SSE
        framing).
        """
        payload: dict[str, object] = {
            "model": model,
            "messages": [{"role": m.role.value, "content": m.content} for m in messages],
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        async for line in stream_lines_or_raise(
            self.name,
            lambda: self._client.stream(
                "POST",
                self._api_url,
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
            ),
        ):
            if not line.startswith(_SSE_DATA_PREFIX):
                continue
            data = line[len(_SSE_DATA_PREFIX) :]
            if data == _SSE_DONE_SENTINEL:
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            delta = _extract_stream_delta(chunk)
            if delta:
                yield delta


def _extract_message_content(body: dict[str, object]) -> str:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise StructuredOutputValidationError(
            raw_response=str(body), validation_error="no choices in response"
        )
    message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
    content = message.get("content")
    if not isinstance(content, str):
        raise StructuredOutputValidationError(
            raw_response=str(body),
            validation_error="choices[0].message.content missing or not a string",
        )
    return content


def _extract_stream_delta(chunk: dict[str, object]) -> str | None:
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        return None
    delta = first_choice.get("delta")
    if not isinstance(delta, dict):
        return None
    content = delta.get("content")
    return content if isinstance(content, str) else None


def _extract_usage(body: dict[str, object]) -> GenerationUsage | None:
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    return GenerationUsage(
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
    )
