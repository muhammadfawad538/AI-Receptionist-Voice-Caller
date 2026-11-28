"""Gemini adapter. Google's Generative Language API has a different shape
from Groq's OpenAI-compatible one: no "system" role in the messages list
(system instructions go in a separate top-level field), and "assistant"
is called "model". This translation is the concrete reason a shared
Protocol earns its keep — call sites write plain Message(role=..., ...)
and never see any of this.
"""

from __future__ import annotations

import json

import httpx
from pydantic import BaseModel, ValidationError

from dispatch.llm.providers._http import post_json_or_raise
from dispatch.llm.types import (
    GenerationUsage,
    Message,
    Role,
    StructuredGenerationResult,
    StructuredOutputValidationError,
)


def _api_url(model: str, api_key: str) -> str:
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"


class GeminiProvider:
    """Implements the `LLMProvider` Protocol structurally (see protocol.py)."""

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        request_timeout_seconds: float = 20.0,
    ) -> None:
        self._api_key = api_key
        # See GroqProvider's constructor: httpx's own default timeout
        # (5s) is too short for a real LLM completion and must be set
        # explicitly — found live, by this exact provider timing out.
        self._client = client or httpx.AsyncClient(timeout=request_timeout_seconds)

    async def generate_structured[T: BaseModel](
        self,
        *,
        messages: list[Message],
        response_model: type[T],
        model: str,
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[T]:
        system_text, contents = _translate_messages(messages)

        generation_config: dict[str, object] = {"responseMimeType": "application/json"}
        if max_tokens is not None:
            generation_config["maxOutputTokens"] = max_tokens

        payload: dict[str, object] = {"contents": contents, "generationConfig": generation_config}
        if system_text is not None:
            payload["systemInstruction"] = {"parts": [{"text": system_text}]}

        body = await post_json_or_raise(
            self.name,
            lambda: self._client.post(_api_url(model, self._api_key), json=payload),
        )

        raw_content = _extract_candidate_text(body)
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


def _translate_messages(messages: list[Message]) -> tuple[str | None, list[dict[str, object]]]:
    """Gemini has one top-level system instruction, not a system message
    interleaved in the turn list. We concatenate every system-role message
    (there's usually exactly one) and translate the rest: user -> "user",
    assistant -> "model" (Gemini's own name for that role).
    """
    system_parts = [m.content for m in messages if m.role == Role.SYSTEM]
    system_text = "\n\n".join(system_parts) if system_parts else None

    contents: list[dict[str, object]] = [
        {"role": "model" if m.role == Role.ASSISTANT else "user", "parts": [{"text": m.content}]}
        for m in messages
        if m.role != Role.SYSTEM
    ]
    return system_text, contents


def _extract_candidate_text(body: dict[str, object]) -> str:
    candidates = body.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise StructuredOutputValidationError(
            raw_response=str(body), validation_error="no candidates in response"
        )
    candidate = candidates[0]
    content = candidate.get("content", {}) if isinstance(candidate, dict) else {}
    parts = content.get("parts") if isinstance(content, dict) else None
    # Every element must be type-checked BEFORE calling .get() on it — a
    # malformed response (e.g. parts: [null] or parts: ["text"]) would
    # otherwise raise AttributeError/TypeError here instead of the
    # StructuredOutputValidationError this whole module promises callers.
    first_part = parts[0] if isinstance(parts, list) and parts else None
    text = first_part.get("text") if isinstance(first_part, dict) else None
    if not isinstance(text, str):
        raise StructuredOutputValidationError(
            raw_response=str(body),
            validation_error="candidates[0].content.parts[0].text missing or not a string",
        )
    return text


def _extract_usage(body: dict[str, object]) -> GenerationUsage | None:
    usage = body.get("usageMetadata")
    if not isinstance(usage, dict):
        return None
    return GenerationUsage(
        prompt_tokens=usage.get("promptTokenCount"),
        completion_tokens=usage.get("candidatesTokenCount"),
        total_tokens=usage.get("totalTokenCount"),
    )
