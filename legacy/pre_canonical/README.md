# Adaptive Research Engine

A Python 3.12, CLI-first research engine with PostgreSQL application records and LangGraph checkpoints. Research content lives in project manifests, documents and external prompts. No agricultural backlog, business report, frontend or paid research is included.

The engine automatically maintains versioned investigation reports, domain living documents and strategic milestone documents, with evidence citations and selective updates. The engine schedules bounded research waves, reserves project/run/task budgets, executes replaceable workers concurrently, extracts claims, checks original passages, performs independent critical review, proposes follow-up tasks and versions decision recommendations. Material decision changes always require human review. Completed external-operation receipts survive process restarts.

New execution profiles support [evidence-first adaptive acquisition](docs/evidence-first-acquisition.md): explicit multilingual search, permission-aware source versions and passages, source-first extraction, coverage-driven followups and GPT Researcher synthesis without repeated acquisition. Historical run configurations remain frozen. The guide includes configuration, offline validation, stage recovery and separately gated live acceptance commands.

## Start locally

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker with Compose and a running daemon. The verified environment used Python 3.12.1, uv 0.11.7 and PostgreSQL 17.7. Initial dependency installation is substantial because GPT Researcher includes document and NLP libraries. You may need internet access and Docker permission. No global Python packages are modified.

```sh
uv sync --locked
test -f .env || cp .env.example .env
docker compose up -d --wait
uv run research-engine db init
uv run research-engine doctor
```

The development database binds only to `127.0.0.1:55432`; its default credentials are for local development. Database data persists in the Compose volume. `db init` runs Alembic migrations and creates checkpoint tables in their own schema; it is safe to repeat.

## Run the synthetic investigation

This uses deterministic fixtures, makes no external requests and requires no API credentials.

```sh
uv run research-engine project create --spec examples/synthetic-project.yaml
# Copy the returned project UUID:
uv run research-engine run start PROJECT_UUID --synthetic
uv run research-engine task list PROJECT_UUID
uv run research-engine budget show PROJECT_UUID
uv run research-engine export PROJECT_UUID --format markdown --output artifacts/synthetic.md
uv run research-engine export PROJECT_UUID --format json --output artifacts/synthetic.json
```

The first investigation generates findings and a novel, dependent task. The next wave executes that task and reaches a bounded stopping condition. Findings reference evidence, claims, original source hashes and immutable document versions. Each imported manifest name must be unique; change its name before reimporting.

For human review, create a fresh project and use `run start PROJECT_UUID --synthetic --human-review`. Resolve every pending review with `review resolve REVIEW_UUID approved --note "Reviewed fixture"`, then `run resume RUN_UUID`. Decisions, source access failures and unresolved questions remain visible in exports.

## Generated documents

Run `uv run research-engine db migrate` after updating an existing installation. Completed tasks now generate detailed reports, wave boundaries maintain affected domain documents, and decision/research milestones create strategic revisions. Rendering is deterministic and makes no model calls; the previous per-task paid synthesis call has been removed.

```sh
uv run research-engine documents list PROJECT_UUID
uv run research-engine documents history PROJECT_UUID DOCUMENT_UUID
uv run research-engine documents show PROJECT_UUID DOCUMENT_UUID --revision 1 --output artifacts/report-v1.md
uv run research-engine documents configure PROJECT_UUID --policy examples/documentation-policy.yaml
uv run research-engine documents refresh PROJECT_UUID
```

Unchanged content is skipped. Historical Markdown/JSON and citation snapshots are retained. See [documentation policies, templates and recovery](docs/documentation-workflow.md) for the per-project configuration and synthetic examples.

## Configure real providers

Live profiles are configured and the default is **Balanced**. Economy reduces development cost; Deep increases reasoning and adds a second evidence assessment. Balanced uses Sol/high for Director and Analyst, Luna/low for Extractor, Terra/medium for Verifier, Opus 5.5/high for Critic and Carbon/high for Synthesis. Astra is configured but unassigned and explicitly approval-gated; automatic fallbacks are empty.

OpenAI/OpenRouter catalogue availability and standard prices were verified using unpaid GET requests. OpenAI, OpenRouter and Tavily keys are present in the existing `.env`. No paid inference or search calls have been executed. See the [model profiles, compatibility findings and staged smoke guide](docs/model-profiles.md) for the full routing/pricing table and current catalogue evidence.

```sh
uv run research-engine models check --profile balanced
uv run research-engine models check --profile balanced --catalogue
uv run research-engine smoke plan --stage connectivity --profile economy --budget-usd 5
uv run research-engine smoke plan --stage retrieval --profile balanced --budget-usd 10
```

Paid smoke commands are prepared in that guide and require `--allow-paid` plus an explicit allocation. The base profiles retain the worker network opt-in guard; only the authorized retrieval smoke derives a temporary network-enabled configuration. Profile ceilings do not authorize expenditure. No domain investigation is started automatically.

## Development checks

```sh
make check
make test-integration
```

The default suite needs neither API keys nor paid calls; PostgreSQL tests skip unless `ARE_TEST_DATABASE_URL` is set. `make test-integration` uses the local development database and cleans up its own synthetic project records. Run `make db-init` first. See [testing](docs/testing.md) for dedicated test databases and optional paid smoke tests.

Verified results: **154 unpaid tests passed**, with the optional paid live test skipped. This includes **66 PostgreSQL integration tests**. The default database-free suite passed **88 tests**. Ruff lint/format, strict mypy, fresh migration upgrade/downgrade/re-upgrade, schema drift and doctor checks passed. The CLI walkthrough produced two completed tasks across two adaptive waves, two evidence records and Markdown/JSON exports.

## Documentation

- [Supplied architecture specification](docs/08-adaptive-research-architecture.md)
- [Implementation architecture](docs/architecture.md) and [decisions](docs/adr/001-persistence-and-recovery.md)
- [Installation and development](docs/development.md)
- [Configuration](docs/configuration.md), [agent configuration](docs/agents.md) and [live model profiles](docs/model-profiles.md)
- [Database schema](docs/schema.md)
- [Workflow and recovery](docs/workflow.md) and [documentation generation](docs/documentation-workflow.md)
- [CLI reference](docs/cli.md)
- [Testing](docs/testing.md), [troubleshooting](docs/troubleshooting.md) and [limitations](docs/limitations.md)
- [Implementation checklist](docs/implementation-checklist.md)

## Operational limits

Reservations prevent overscheduling against allocations; they cannot impose a billing cap on autonomous GPT Researcher internals or an already in-flight provider request. Provider-reported charges, upstream worker estimates and standard-rate model estimates are retained separately; reasoning tokens are included once in output totals. Unknown/failed work is conservatively charged at its full allocation. Configure provider-side spending caps as well.

Claim verification requires an accessible original passage and a matching semantic/jurisdiction/date/scope assessment. It is an automated assessment, not human certification. Reports, model agreement and imported documents do not independently establish truth. Uncertain external-call outcomes pause for human investigation instead of automatic replay.

Objective-led projects now receive versioned initial and wave plans, evidence-based acceptance assessments and project-specific worker instructions. Start with [the strategic project guide](docs/planning-and-strategy.md) and [the complete manifest example](examples/strategic-project.yaml). No live investigation has been executed.

Execution limits now count cumulative active processing and exclude human approval waiting. The timer persists across restarts; total elapsed time remains visible separately. See [active processing time](docs/active-processing-time.md).
