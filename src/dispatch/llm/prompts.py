"""A versioned, file-based prompt registry.

Prompts live in `src/dispatch/llm/prompts/<name>/v<N>.txt`, not as inline
strings in code. This matters for two reasons:
- A prompt change is a reviewable diff on its own file, not buried in a
  Python string literal.
- M8's evals need to compare how a change to a prompt affects measured
  quality — that requires each version to keep existing on disk, addressable
  by an explicit version number, not silently overwritten.

Templating uses `string.Template` ($var), not `str.format()` ({var}).
Prompts routinely contain literal JSON examples in curly braces (e.g. "return
{"intent": "...", "urgency": "..."}") — `.format()` would try to interpret
every one of those as a placeholder and crash on the first one it can't
fill. `$var` syntax doesn't collide with literal braces at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from string import Template

_VERSION_FILE_PATTERN = re.compile(r"^v(\d+)\.txt$")

DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


class PromptNotFoundError(Exception):
    """A requested prompt name or version doesn't exist on disk."""


@dataclass(frozen=True)
class PromptTemplate:
    """One loaded, versioned prompt, ready to render with variables."""

    name: str
    version: int
    template: str

    def render(self, **variables: str) -> str:
        """Fills in `$variable` placeholders. Raises KeyError (via
        string.Template) if the prompt references a variable the caller
        didn't supply — a missing variable should be a loud, immediate
        error, not a prompt silently sent to the model with "$foo" in it.
        """
        return Template(self.template).substitute(**variables)


class PromptRegistry:
    """Loads prompt files from a directory. One instance per process is
    enough — prompt text doesn't change while the app is running.
    """

    def __init__(self, prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> None:
        self._prompts_dir = prompts_dir

    def get(self, name: str, version: int) -> PromptTemplate:
        """Load an EXPLICIT version. Call sites pin a version on purpose —
        see `latest()` for why "always use the newest" is not the default.
        """
        path = self._prompts_dir / name / f"v{version}.txt"
        if not path.is_file():
            raise PromptNotFoundError(f"no prompt file at {path}")
        return PromptTemplate(name=name, version=version, template=path.read_text(encoding="utf-8"))

    def latest_version(self, name: str) -> int:
        """The highest version number available for a prompt name.

        Deliberately NOT what `get()` defaults to: a call site should pin
        an explicit version (e.g. via the router's task-type mapping in
        T4), so a new prompt version doesn't silently change behavior for
        every caller the moment the file lands. `latest_version()` is for
        tooling (e.g. "what's the newest version of X?") and for the one
        legitimate use in M8's evals: deliberately testing against latest.
        """
        prompt_dir = self._prompts_dir / name
        if not prompt_dir.is_dir():
            raise PromptNotFoundError(f"no prompt directory at {prompt_dir}")

        versions = [
            int(match.group(1))
            for path in prompt_dir.iterdir()
            if (match := _VERSION_FILE_PATTERN.match(path.name))
        ]
        if not versions:
            raise PromptNotFoundError(f"no versioned prompt files (v<N>.txt) in {prompt_dir}")
        return max(versions)
