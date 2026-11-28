"""One-off operational script: set a real password on the `dispatch_app`
role (created with no password by the
`create least privilege app role and grants` migration, specifically so
the password never lives in a migration file checked into git) and write
the resulting connection string into .env as APP_DATABASE_URL.

Run once, after `alembic upgrade head` has created the role:

    uv run python scripts/provision_app_role.py

Safe to re-run: it rotates the password each time and rewrites .env,
which is exactly what you'd want if the password ever needed rotating.

This script deliberately lives outside src/dispatch — it's an operational
tool run by a human, not application code imported at runtime.
"""

from __future__ import annotations

import asyncio
import secrets
import string
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from sqlalchemy import text

from dispatch.config import get_settings
from dispatch.db.session import create_migrations_engine

APP_ROLE = "dispatch_app"
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
SPECIAL_CHARS = "!@#$%^&*-_"


def generate_strong_password(length: int = 40) -> str:
    """A cryptographically random password guaranteed to include at least
    one upper-case letter, one lower-case letter, one digit, and one
    special character — Neon's control plane rejects passwords that don't,
    as we found out probing this interactively before writing this script.
    """
    alphabet = string.ascii_letters + string.digits + SPECIAL_CHARS
    required = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice(SPECIAL_CHARS),
    ]
    rest = [secrets.choice(alphabet) for _ in range(length - len(required))]
    password_chars = required + rest
    secrets.SystemRandom().shuffle(password_chars)
    return "".join(password_chars)


def build_app_connection_string(owner_url: str, password: str) -> str:
    """Same host/database/query-string as the owner's URL — only the
    username and password change, to the app role and its new password.

    The password includes URL-structural characters (@, #, %, &) by design
    (Neon's control plane rejects weak passwords), so it MUST be
    percent-encoded before going into the URL. An unescaped '#', for
    example, would be parsed as the start of a URL fragment, silently
    truncating everything after it — found by hitting exactly this bug on
    the first attempt.
    """
    parts = urlsplit(owner_url)
    netloc = f"{quote(APP_ROLE, safe='')}:{quote(password, safe='')}@{parts.hostname}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def upsert_env_var(env_path: Path, key: str, value: str) -> None:
    """Replace `key=...`'s line if present, else append a new line. Never
    prints `value` — it's a secret.
    """
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    new_line = f"{key}={value}"
    for i, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[i] = new_line
            break
    else:
        lines.append(new_line)
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main() -> None:
    settings = get_settings()
    if settings.database_url is None:
        raise SystemExit("DATABASE_URL is not set — see .env.example.")

    password = generate_strong_password()
    escaped_password = password.replace("'", "''")  # defensive; we control every char class

    engine = create_migrations_engine(settings)
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f"ALTER ROLE \"{APP_ROLE}\" PASSWORD '{escaped_password}'"))
            await conn.commit()
    finally:
        await engine.dispose()

    app_url = build_app_connection_string(settings.database_url.get_secret_value(), password)
    upsert_env_var(ENV_PATH, "APP_DATABASE_URL", app_url)
    print(f"Password set on role '{APP_ROLE}' and APP_DATABASE_URL written to {ENV_PATH}.")
    print("(The password itself is never printed.)")


if __name__ == "__main__":
    asyncio.run(main())
