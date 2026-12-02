"""OpenAI adapter (docs/adr/0023) — opt-in, paid, used only when
`OPENAI_API_KEY` is actually configured (same enable-by-presence pattern
as Groq/Gemini). OpenAI's chat-completions API is the wire format
`_openai_compatible.py` is built from, so this is a two-line subclass.
"""

from __future__ import annotations

from dispatch.llm.providers._openai_compatible import OpenAICompatibleProvider


class OpenAIProvider(OpenAICompatibleProvider):
    name = "openai"
    _api_url = "https://api.openai.com/v1/chat/completions"
