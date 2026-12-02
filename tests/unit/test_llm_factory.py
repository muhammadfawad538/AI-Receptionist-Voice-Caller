"""Unit tests for build_gateway()'s configuration logic — no real API
calls, just verifying the fail-fast checks and successful wiring.
"""

from __future__ import annotations

import pytest

from dispatch.config import Settings
from dispatch.llm.factory import _TASK_TIERS, GatewayConfigurationError, build_gateway
from dispatch.llm.gateway import Gateway
from dispatch.llm.router import TaskType


@pytest.fixture(autouse=True)
def _isolated_from_real_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests assert on the ABSENCE of provider config — they must
    not see real OS environment variables (e.g. a GROQ_API_KEY actually
    set outside .env), the same reasoning as test_config.py's
    test_defaults_with_no_env. `_env_file=None` alone only skips the .env
    FILE source; it does not stop pydantic-settings reading real env vars.
    """
    for key in (
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
        "GROQ_FAST_MODEL",
        "GEMINI_FAST_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_FAST_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg, arg-type]


def test_no_provider_configured_raises_clear_error() -> None:
    with pytest.raises(GatewayConfigurationError, match="No LLM provider is configured"):
        build_gateway(_settings())


def test_groq_key_without_model_raises_clear_error() -> None:
    with pytest.raises(GatewayConfigurationError, match="GROQ_FAST_MODEL"):
        build_gateway(_settings(groq_api_key="fake-key"))


def test_gemini_key_without_model_raises_clear_error() -> None:
    with pytest.raises(GatewayConfigurationError, match="GEMINI_FAST_MODEL"):
        build_gateway(_settings(gemini_api_key="fake-key"))


def test_groq_only_builds_a_working_gateway() -> None:
    gateway = build_gateway(_settings(groq_api_key="fake-key", groq_fast_model="fake-model"))
    assert isinstance(gateway, Gateway)


def test_every_task_type_has_a_tier_registered() -> None:
    """Found live: adding a new TaskType to router.py without ALSO
    registering it in factory._TASK_TIERS raises RoutingError the first
    time anything real calls it — caught by M3 T5's end-to-end test, not
    by any unit test, because unit tests build their own Router with
    whatever tiers they need. This test is the permanent guard against
    that gap recurring for a future TaskType (e.g. in M4).
    """
    missing = set(TaskType) - set(_TASK_TIERS)
    assert not missing, f"TaskType(s) with no tier registered in factory._TASK_TIERS: {missing}"


def test_both_providers_configured_builds_a_working_gateway() -> None:
    gateway = build_gateway(
        _settings(
            groq_api_key="fake-key",
            groq_fast_model="fake-groq-model",
            gemini_api_key="fake-key",
            gemini_fast_model="fake-gemini-model",
        )
    )
    assert isinstance(gateway, Gateway)


def test_openai_key_without_model_raises_clear_error() -> None:
    with pytest.raises(GatewayConfigurationError, match="OPENAI_FAST_MODEL"):
        build_gateway(_settings(openai_api_key="fake-key"))


def test_openai_only_builds_a_working_gateway() -> None:
    gateway = build_gateway(_settings(openai_api_key="fake-key", openai_fast_model="fake-model"))
    assert isinstance(gateway, Gateway)


def test_openai_is_tried_before_groq_and_gemini_when_all_three_are_configured() -> None:
    """docs/adr/0023: OpenAI exists to GUARANTEE lower/more consistent
    latency than the free tiers on a day they're rate-limited, which only
    holds if it's the primary path — a fallback that's only reached once
    the free providers already failed wouldn't help the demo-recording
    use case this was built for at all.
    """
    gateway = build_gateway(
        _settings(
            openai_api_key="fake-key",
            openai_fast_model="fake-openai-model",
            groq_api_key="fake-key",
            groq_fast_model="fake-groq-model",
            gemini_api_key="fake-key",
            gemini_fast_model="fake-gemini-model",
        )
    )
    assert [p.name for p in gateway._providers] == ["openai", "groq", "gemini"]
