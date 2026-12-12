# Installation and development

Use Python 3.12 (`.python-version`), uv and a running Docker daemon. Installation is `uv sync --locked`; development dependencies are included. The locked packages were installed successfully on macOS arm64 using uv's CPython 3.12.1. Dependency resolution requires package-index access; it does not require research provider credentials.

Run `docker compose up -d --wait`, then `uv run research-engine db init`. Compose creates a dedicated named volume and runs `scripts/init-db.sql` on first initialization. Alembic also ensures the `research` schema exists, so an existing external PostgreSQL database can be initialized without the Compose entrypoint. `db init` and `db migrate` both apply the application migrations.

Local defaults are research/research on port 55432. Use `POSTGRES_PASSWORD` and a matching `ARE_DATABASE_URL` (`postgresql+asyncpg://`) for different credentials. Older databases may still hold an empty or historical `checkpoints` schema from the retired controller; nothing reads or drops it. Set a distinct database/role in shared environments. Application project isolation uses composite foreign keys and scoped queries, not database row-level access control.

`make check` runs Ruff lint, formatting, strict mypy and the default test suite. `make test-integration` runs real PostgreSQL tests with mocked agents. Tests never use live model/search services. Dependencies are locked; updates should use `uv lock --upgrade-package NAME` followed by the complete check suite and installed worker contract test.

Create future migrations with `uv run alembic revision --autogenerate -m 'description'`, review the DDL, then `uv run research-engine db migrate`. Migration introspection is restricted to the research schema. `uv run alembic check` detects model drift.

Do not remove the Compose volume unless you intend to delete the database. Original documents and generated artifacts live outside PostgreSQL in separate configurable directories. Back up both directories together with the database; recovery cannot load an external-operation receipt if its referenced artifact file is missing.

No prerequisites were globally installed. Docker and uv were already available. Some GPT Researcher document formats may need system libraries or optional packages; the engine's original-source verifier currently supports UTF-8 text, HTML and PDFs. Other formats should be converted to text/PDF before use.
