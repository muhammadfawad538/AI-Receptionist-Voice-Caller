"""Unit tests for Settings: fail-fast validation and secret masking.

These are the two production guarantees M0 Step A promised:
1. A bad/missing config value is caught at startup, not mid-call.
2. A secret never renders as plain text, even by accident.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from dispatch.config import Environment, Settings


def test_defaults_with_no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no environment variables set, Settings still constructs with safe defaults."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.environment is Environment.LOCAL
    assert settings.log_level == "INFO"
    assert settings.groq_api_key is None


def test_typo_in_env_file_rejected(tmp_path: Path) -> None:
    """A typo'd key in .env (e.g. GROK_API_KEY instead of GROQ_API_KEY) must fail loudly.

    Note: this only applies to the .env *file* source. Stray OS environment
    variables are invisible to pydantic-settings by design — it looks up each
    field's exact name rather than scanning os.environ — so a typo'd env var
    set via `export`/`$env:` is silently ignored, not rejected. The .env file
    is the channel most config typos actually happen on, so that's what we
    guard here.
    """
    env_path = tmp_path / ".env"
    env_path.write_text("GROK_API_KEY=oops-this-is-a-typo\n")

    with pytest.raises(ValidationError):
        Settings(_env_file=env_path)  # type: ignore[call-arg]


def test_secret_is_masked_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    """SecretStr must never leak the real value through repr/str, e.g. in logs or tracebacks."""
    monkeypatch.setenv("GROQ_API_KEY", "sk-super-secret-value")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert "sk-super-secret-value" not in repr(settings)
    assert "sk-super-secret-value" not in str(settings)
    assert settings.groq_api_key is not None
    assert settings.groq_api_key.get_secret_value() == "sk-super-secret-value"


def test_invalid_environment_value_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENVIRONMENT must be one of the known Environment values."""
    monkeypatch.setenv("ENVIRONMENT", "staging-typo")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]
