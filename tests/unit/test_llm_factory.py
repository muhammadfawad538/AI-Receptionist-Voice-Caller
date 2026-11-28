"""Unit tests for build_gateway()'s configuration logic — no real API
calls, just verifying the fail-fast checks and successful wiring.
"""

from __future__ import annotations

import pytest

from dispatch.config import Settings
from dispatch.llm.factory import GatewayConfigurationError, build_gateway
from dispatch.llm.gateway import Gateway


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
