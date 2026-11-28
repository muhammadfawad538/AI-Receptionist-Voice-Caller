"""Unit tests for the prompt registry: versioned loading, rendering, and
the deliberate failure modes (missing prompt, missing variable).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dispatch.llm.prompts import DEFAULT_PROMPTS_DIR, PromptNotFoundError, PromptRegistry


@pytest.fixture
def registry(tmp_path: Path) -> PromptRegistry:
    prompt_dir = tmp_path / "greet"
    prompt_dir.mkdir()
    (prompt_dir / "v1.txt").write_text("Hello, $name!", encoding="utf-8")
    (prompt_dir / "v2.txt").write_text("Hi there, $name. How can I help?", encoding="utf-8")
    return PromptRegistry(prompts_dir=tmp_path)


def test_get_loads_the_exact_requested_version(registry: PromptRegistry) -> None:
    prompt = registry.get("greet", version=1)
    assert prompt.version == 1
    assert prompt.render(name="Sam") == "Hello, Sam!"


def test_get_different_version_is_different_text(registry: PromptRegistry) -> None:
    v2 = registry.get("greet", version=2)
    assert v2.render(name="Sam") == "Hi there, Sam. How can I help?"


def test_get_missing_prompt_raises(registry: PromptRegistry) -> None:
    with pytest.raises(PromptNotFoundError):
        registry.get("does_not_exist", version=1)


def test_get_missing_version_raises(registry: PromptRegistry) -> None:
    with pytest.raises(PromptNotFoundError):
        registry.get("greet", version=99)


def test_latest_version_returns_the_highest_number(registry: PromptRegistry) -> None:
    assert registry.latest_version("greet") == 2


def test_render_with_missing_variable_raises(registry: PromptRegistry) -> None:
    prompt = registry.get("greet", version=1)
    with pytest.raises(KeyError):
        prompt.render()  # "$name" never filled in


def test_real_classify_call_intent_prompt_loads_and_renders() -> None:
    """The actual shipped prompt (not a fixture) — a smoke test that it
    exists, loads, and its one variable renders.
    """
    registry = PromptRegistry(prompts_dir=DEFAULT_PROMPTS_DIR)
    prompt = registry.get("classify_call_intent", version=1)
    rendered = prompt.render(message="My furnace is making a loud noise.")
    assert "My furnace is making a loud noise." in rendered
    assert "$message" not in rendered
