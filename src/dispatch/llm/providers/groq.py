"""Groq adapter. Groq's API is OpenAI-compatible (chat completions shape) —
see `_openai_compatible.py` for the shared implementation this and
`openai.py` are both built from.
"""

from __future__ import annotations

from dispatch.llm.providers._openai_compatible import OpenAICompatibleProvider


class GroqProvider(OpenAICompatibleProvider):
    name = "groq"
    _api_url = "https://api.groq.com/openai/v1/chat/completions"
