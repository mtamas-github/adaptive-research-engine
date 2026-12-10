"""Refuse to continue unless the effective settings point at the business database.

Run with the business settings exported (``set -a && . ./.env.business && set +a``) and
chain the next command with ``&&``. Checks, using the settings the engine will use:
the database and checkpoint URLs name the same business database, the connected role is
the expected non-superuser owner, the database carries the business marker, and the
document and artifact directories exist outside the repository. Exits 1 on any failure.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg

from research_engine.config import Settings

DATABASE = "research_business"
ROLE = "research_business"
MARKER = "are:business-database"
REPOSITORY = Path(__file__).resolve().parents[1]


async def database_facts(url: str) -> tuple[str, str, bool, str | None]:
    connection = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        row = await connection.fetchrow(
            "SELECT current_database() AS db, current_user AS role, "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS superuser, "
            "shobj_description((SELECT oid FROM pg_database WHERE datname = current_database()),"
            " 'pg_database') AS marker"
        )
    finally:
        await connection.close()
    assert row is not None
    return row["db"], row["role"], row["superuser"], row["marker"]


def main() -> int:
    settings = Settings()
    problems: list[str] = []
    for name, url in (("database", settings.database_url), ("checkpoint", settings.checkpoint_url)):
        parts = urlsplit(url)
        if parts.path.lstrip("/") != DATABASE or parts.username != ROLE:
            problems.append(f"{name} URL names {parts.username}@{parts.path.lstrip('/')}")
    db, role, superuser, marker = asyncio.run(database_facts(settings.database_url))
    if (db, role) != (DATABASE, ROLE) or superuser:
        problems.append(f"connected as {role}@{db} (superuser={superuser})")
    if marker != MARKER:
        problems.append(f"database marker is {marker!r}, not {MARKER!r}")
    for name, path in (("storage", settings.storage_dir), ("artifact", settings.artifact_dir)):
        resolved = path.expanduser().resolve()
        if not path.is_absolute() or not resolved.is_dir():
            problems.append(f"{name} directory {path} is not an existing absolute directory")
        elif resolved.is_relative_to(REPOSITORY):
            problems.append(f"{name} directory {path} is inside the repository")
    if settings.storage_dir.resolve() == settings.artifact_dir.resolve():
        problems.append("storage and artifact directories are the same")
    if problems:
        for problem in problems:
            print(f"REFUSED: {problem}", file=sys.stderr)
        return 1
    print(
        f"OK: {role}@{db} ({marker}); documents {settings.storage_dir}; "
        f"artifacts {settings.artifact_dir}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
