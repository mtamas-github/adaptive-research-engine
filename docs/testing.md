# Testing

The tests never require real model or search credentials and never make paid calls. Pipeline tests drive the real pipeline with simulated models and a fake web supplied through `Deps` (`tests/pipeline/pipeline_fakes.py`); they do not monkeypatch pipeline internals (`tests/pipeline/test_no_internal_patching.py` enforces this).

```sh
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
```

## PostgreSQL integration


Without `ARE_TEST_DATABASE_URL`, about half the suite (every PostgreSQL-backed test) is skipped. Use the disposable `research_test` database in the existing container:

```sh
docker compose up -d --wait
make test-db   # create (if missing) and migrate research_test; idempotent
make check     # lint, types and the full suite against research_test
```

`make test-db` positively identifies its target before touching it: the name must end in `_test`, the URL must name exactly that database, and the database must carry the comment `are:disposable-test-database`, which `make test-db` sets only on a database it creates itself. The test `database` fixture fails (not skips) on any database without that marker; the only exception is the existing explicit `ARE_M3_OFFLINE_CLONE` opt-in for an `m3_offline_*` replay clone. `make test-db` sets `ARE_DATABASE_URL` only for the migration command. Never run `research-engine db init` without it for tests: the defaults point at the production `research` database.

When running pytest yourself, set **only** `ARE_TEST_DATABASE_URL`:

```sh
ARE_TEST_DATABASE_URL=postgresql+asyncpg://research:research@127.0.0.1:55432/research_test uv run pytest
```

Do not also export `ARE_DATABASE_URL` in the test shell. Some tests build `Settings` from explicit values, and the extra environment variables leak into them and cause false failures.

Tests create uniquely named synthetic projects and remove only their own application records. They do not drop schemas or overwrite an existing project. A fresh PostgreSQL instance is recommended for migration upgrade/downgrade validation.


## What the suite covers

| Area | Tests |
|---|---|
| Pipeline execution, research plans, gaps, follow-up, discovery | `tests/pipeline/test_research_*.py`, `test_follow_up.py`, `test_discovery_outcomes.py`, `test_stages.py`, `test_execution_modes.py` |
| Programmes, child investigations, authorisations, proposals | `tests/pipeline/test_programme*.py`, `test_investigations.py`, `test_proposals.py` |
| Ledger admission, charging, interruption and recovery | `tests/pipeline/test_ledger.py`, `test_accounting_and_safety.py`, `test_failure_reporting.py`, `test_repository.py` |
| Retrieval safety: permissions, robots, redirects, DNS, open-web policy | `tests/pipeline/test_policy.py`, `test_open_web_policy.py`, `test_redirect_failures.py`, `test_dns_failures.py`, `test_link_following.py`, `tests/test_robots.py`, `tests/test_html_document.py` |
| Report rendering and evidence labelling | `tests/pipeline/test_report_render.py`, `test_quality_rules.py` |
| Historical exports of retired-controller runs | `tests/test_canonical_research_exports.py` |
| Financial summary and historical reconciliation | `tests/test_accounting.py` |
| Project import and manifest validation | `tests/test_project_import.py`, `tests/test_core.py` |
| Project documents | `tests/test_documentation.py` |
| Model profiles and premium approval | `tests/test_model_profiles.py` |
| CLI surface and `run cancel` | `tests/test_core.py`, `tests/test_cli_run_cancel.py` |

`tests/pipeline/test_research_quality.py` replays recorded inputs from the untracked `tests/fixtures/` directory; restore the private regression-fixtures archive before running it on a fresh checkout.

## Paid checks

There is no paid test in the suite. Live acceptance is a separately approved `pipeline run --allow-paid` against a disposable or business database, with its own budget and acceptance checklist. Offline tests are not evidence of live model acceptance.
