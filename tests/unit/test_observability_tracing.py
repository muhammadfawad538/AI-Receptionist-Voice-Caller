"""Unit tests for traced_span — the no-op path needs no credentials;
the real-client path uses throwaway fake credentials (Langfuse's own
export, which would need real credentials, happens asynchronously in
the background and is never exercised or asserted on here — only the
local span-creation mechanics this project's own code is responsible
for).
"""

from __future__ import annotations

import pytest
from langfuse import Langfuse

from dispatch.config import Settings
from dispatch.observability.tracing import build_langfuse_client, traced_span


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg, arg-type]


@pytest.fixture(autouse=True)
def _isolated_from_real_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(key, raising=False)


def test_build_langfuse_client_returns_none_when_unconfigured() -> None:
    assert build_langfuse_client(_settings()) is None


def test_build_langfuse_client_returns_a_client_when_configured() -> None:
    client = build_langfuse_client(
        _settings(langfuse_public_key="pk-fake", langfuse_secret_key="sk-fake")  # noqa: S106
    )

    assert isinstance(client, Langfuse)
    client.shutdown()


@pytest.mark.asyncio
async def test_traced_span_is_a_no_op_when_client_is_none() -> None:
    async with traced_span(None, "test-span") as span:
        assert span is None


@pytest.mark.asyncio
async def test_traced_span_yields_a_real_span_when_client_is_configured() -> None:
    client = Langfuse(public_key="pk-fake", secret_key="sk-fake", host="https://cloud.langfuse.com")  # noqa: S106
    try:
        async with traced_span(
            client, "test-span", as_type="generation", model="fake-model"
        ) as span:
            assert span is not None
            span.update(usage_details={"input": 10, "output": 5})
    finally:
        client.shutdown()


@pytest.mark.asyncio
async def test_traced_span_still_raises_the_exact_exception_a_caller_raised() -> None:
    """Confirms the PII-leak fix (re-raising outside Langfuse's own
    `with` block, see tracing.py's long comment) doesn't change what a
    caller sees: gateway.py's provider fallback and graph.py's node
    error paths both depend on the ORIGINAL exception type and message
    surviving unchanged.
    """
    client = Langfuse(public_key="pk-fake", secret_key="sk-fake", host="https://cloud.langfuse.com")  # noqa: S106
    try:
        with pytest.raises(ValueError, match="raw secret value: do-not-leak-this"):
            async with traced_span(client, "test-span"):
                raise ValueError("raw secret value: do-not-leak-this")
    finally:
        client.shutdown()


@pytest.mark.asyncio
async def test_traced_span_update_call_carries_only_the_exception_type_name() -> None:
    """The actual PII-leak fix under test: the span itself must only
    ever see the exception's TYPE NAME, never its message — the message
    is exactly what a caller already builds from potentially-sensitive
    content (ProviderUnavailableError's provider response body, a
    pydantic ValidationError's raw input_value).
    """
    client = Langfuse(public_key="pk-fake", secret_key="sk-fake", host="https://cloud.langfuse.com")  # noqa: S106
    seen: dict[str, object] = {}
    try:
        with pytest.raises(RuntimeError):
            async with traced_span(client, "test-span") as span:
                assert span is not None
                span.update = lambda **kwargs: seen.update(kwargs)  # type: ignore[method-assign]
                raise RuntimeError("raw secret value: do-not-leak-this")
    finally:
        client.shutdown()

    assert seen == {"level": "ERROR", "status_message": "RuntimeError"}
    assert "do-not-leak-this" not in str(seen)
