# Testing

The default tests never require real model/search credentials or paid calls.

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

Unit tests cover invalid configuration/capabilities, independent secret handling, strict structured outputs, task transitions/DAG cycles, canonicalization, storage integrity and isolation, evidence passage rules, unsafe URLs, log allowlisting and CLI discovery. Adapter tests mock SDK/subprocess calls to check explicit OpenAI/OpenRouter fallback recording and per-request environment isolation. Installed GPT Researcher interfaces are checked through AST introspection without instantiating paid clients.

## PostgreSQL integration

Without `ARE_TEST_DATABASE_URL`, about half the suite (every PostgreSQL-backed test) is skipped. Use the disposable `research_test` database in the existing container:

```sh
docker compose up -d --wait
make test-db   # create (if missing) and migrate research_test; idempotent
make check     # lint, types and the full suite against research_test
```

`make test-db` positively identifies its target before touching it: the name must end in `_test`, both URLs must name exactly that database, and the database must carry the comment `are:disposable-test-database`, which `make test-db` sets only on a database it creates itself. The test `database` fixture fails (not skips) on any database without that marker; the only exception is the existing explicit `ARE_M3_OFFLINE_CLONE` opt-in for an `m3_offline_*` replay clone. `make test-db` sets `ARE_DATABASE_URL`/`ARE_CHECKPOINT_URL` only for the migration command. Never run `research-engine db init` without them for tests: the defaults point at the production `research` database.

When running pytest yourself, set **only** `ARE_TEST_DATABASE_URL`:

```sh
ARE_TEST_DATABASE_URL=postgresql+asyncpg://research:research@127.0.0.1:55432/research_test uv run pytest
```

Do not also export `ARE_DATABASE_URL` or `ARE_CHECKPOINT_URL` in the test shell. Some tests build `Settings` from explicit values, and the extra environment variables leak into them and cause false failures.

Tests create uniquely named synthetic projects and remove only their own application records. They do not drop schemas or overwrite an existing project. Checkpoint rows have UUID thread IDs and can remain after tests. A fresh PostgreSQL instance is recommended for migration upgrade/downgrade validation.

Integration scenarios cover migrations, scoped repositories, composite foreign-key isolation, deduplication, explicit prerequisites, cycles, atomic concurrent reservations, bounded task/provider retries, original-source deduplication/versioning, dependent scheduling, dynamic discovery and targeted contradictions. The main E2E runs two adaptive waves and verifies evidence, findings, task dependencies, stopping and report references.

The second E2E persists a human interrupt, destroys the in-process engine objects, records approval and resumes from PostgreSQL without repeating the completed task. Another test interrupts mid-wave after committed extraction and recovers without repeated completed worker calls or duplicate findings. Ambiguous unreceipted calls block automatic replay. Separate tests check actual concurrency caps, exhausted budget preventing dispatch, source-access failure producing a blocked task, irrelevant citations rejected, original local documents, and material decision revisions requiring approval.

## Optional paid smoke test

Configure the selected profiles, assignments and exported credentials, then explicitly run:

```sh
ARE_RUN_PAID_TESTS=1 uv run pytest -m live
# Or:
uv run research-engine models check --connect
```

These commands incur expenditure and are not part of default verification. They test chosen remote model support, not business conclusions. A real GPT Researcher smoke test is an explicitly configured `run start PROJECT_UUID` after reviewing network and budget settings. It was not executed during implementation. Provider-side billing caps remain necessary.

## Configured-profile regression coverage

Unpaid tests verify all three profile selections, exact Balanced assignments, premium approval/fallback guards, allowed reasoning efforts, router token parameters, standard pricing mismatch rejection, no double counting of reasoning tokens, provider-reported versus estimated costs, LangChain callback metadata, installed ChatOpenAI request construction, GPT Researcher keyword/embedding independence, additional verification receipts and staged smoke budgets. Both smoke paths have unpaid planning/guard checks; connectivity execution is also tested with mocked agents and PostgreSQL. Current unpaid catalogue results are saved separately from inference validation.

The preferred explicitly authorized paid checks are the two `smoke run` commands in [model profiles](model-profiles.md), which persist operation receipts and usage. The optional legacy `ARE_RUN_PAID_TESTS=1 pytest -m live` is a single verifier probe, not the complete staged validation.

## Documentation verification

The default suite includes pure rendering/classification, policy validation, template sandbox, citation closure, section-specific fingerprints and concurrent atomic-storage checks. PostgreSQL tests demonstrate all three levels, selective domain refresh, milestone gating, concurrent event replay, human approval history, per-type template changes, bounded failures, project isolation, domain inheritance and recovery without repeating a paid-worker receipt. All use synthetic records. Migration checks include upgrade/backfill/downgrade/re-upgrade on a disposable database.

## Planning regression and migration checks

`tests/test_planning.py` covers broad-objective decomposition, new domains, wave backlog changes, historical relevance beyond 50 findings, risks/contradictions, methodology propagation, initial/scope approval, independent evidence gates, decision readiness, reopening and incomplete budget outcomes. Installed-worker tests verify `agent`/`role` instruction binding and project depth/breadth. PostgreSQL tests exercise plan/document revisions and persistence.

Run the full unpaid suite with `make check` (after `make test-db`). Run `uv run python scripts/check_planning_migration.py` for a disposable local database upgrade/downgrade/re-upgrade check that preserves a legacy task and checkpoint table. The paid live test remains opt-in and skipped.

The current unpaid baseline is **131 passed, 1 paid test skipped**, including **53 PostgreSQL tests**. The database-free suite is **78 passed, 54 skipped**. The migration probe also verifies that downgrade refuses to erase new strategy history.

| Requested synthetic acceptance scenario | Regression coverage |
| --- | --- |
| Broad objective → initial plan; previously unspecified domain | `test_broad_objective_initial_plan_domain_methodology_and_versions` |
| Evidence reprioritizes backlog; obsolete work deferred/cancelled | `test_wave_evidence_changes_backlog_and_documents` |
| Early finding survives >50 findings; historical contradictions/risks retained | `test_early_finding_contradictions_risks_and_full_decisions_in_context` |
| Imported background remains unverified | Import provenance test and local-document regression in `test_postgres.py` |
| Methodology reaches worker | Broad-objective regression and mocked actual subprocess entry in `test_model_profiles.py` |
| One claim cannot resolve broad coverage | `test_one_claim_cannot_resolve_broad_objective_or_decision_requirements` |
| Contradictory evidence reopens conclusion | `test_contradiction_reopens_old_conclusion_and_preserves_history` |
| Decisions gated by explicit evidence and human review | Full-decision evidence and final-human-gate regressions |
| Budget exhaustion reports incomplete investigation | `test_budget_exhaustion_is_an_incomplete_investigation` |
| Documents reflect evolving strategy | Wave/backlog regression and versioned documentation suite |

Additional tests cover invalid DAG revisions, initial-plan restart/approval, material objective changes, fresh receipt epochs for reopened tasks, mandatory deliverables, and opt-in milestone synthesis.

## Planning failure regressions

`tests/test_planning_failures.py` exercises original/retry exception retention, safe redaction, timeout wall bounds, output-token versus schema failure classification, missing usage after retry, workflow deadline refusal, exact request artifacts before failure, released reservations, terminal-run restart and actionable nonzero CLI errors. All provider outcomes are mocked. Full initial background and methodology retention is checked with a long synthetic document.

## Active processing regression coverage

`tests/test_runtime.py` covers a 10-minute plan followed by a 30-minute review, idle time after approval, restart persistence, five-second checkpoints, abrupt-process recovery, legacy overlapping operations, parallel workers sharing one timer, cumulative-limit enforcement and provider deadlines using remaining active time. The final completion-review regression also waits across a simulated day before resuming. Migration QA verifies unchanged historical fields and refuses timing-history loss on downgrade. All research/provider behavior in these checks is synthetic or mocked.
