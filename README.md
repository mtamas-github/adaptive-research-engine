# Adaptive Research Engine

Persistent question-driven research with PostgreSQL, explicit source permissions, retained original passages, independent verification, financial receipts and human approvals.

## Research execution

Every investigation runs through the factual pipeline in `src/research_engine/pipeline/`, started with `research-engine pipeline run BRIEF.yaml --allow-paid`. Code controls the research plan: the planner proposes searches and links for the open criteria, the run fetches and retains permitted originals, extracts passages, verifies evidence independently, and the assessor judges each criterion against verified evidence. Persistent plans and gaps carry over between rounds and runs. The writer renders a citation-validated report; resource-limited work produces a labelled partial report with the unresolved criteria. A programme brief can run authorised child investigations as separate runs whose knowledge is reintegrated into the parent. The pipeline's ledger admits and charges every provider call against the brief's limits; an interrupted run resumes under its recorded fingerprint without repeating settled work.

The earlier strategic controller (a LangGraph engine with director planning, human-review gates and checkpoints) was retired in Phase F. Its historical runs, tasks, reviews, plans, budgets and usage stay in the database and remain readable and exportable. See [the responsibility audit](docs/deterministic-execution-audit.md) for what was removed and what replaced it.

## Installation and unpaid checks

```sh
uv sync --locked
docker compose up -d --wait
uv run research-engine db init
make check
uv run research-engine doctor --profile balanced
```

Set `OPENAI_API_KEY`, `OPENROUTER_API_KEY` and `TAVILY_API_KEY` in `.env` as required by the profiles actually dispatched. Credentials are never included in configuration snapshots/logs. Provider endpoints stay isolated. `models check --catalogue` performs unpaid catalogue GETs; it never runs inference.

`ARE_TEST_DATABASE_URL` enables PostgreSQL regressions against an isolated test database (see [testing](docs/testing.md)). Do not point the test variable at production. Tests use fake providers and fictional evidence; they do not establish research findings.

## Project and execution configuration

Project methodology, objectives, evidence criteria, source policies, background documents, decisions, deliverables and approval gates are configured through the project specification. Export its schema with `research-engine project schema`; validate it with `research-engine project validate PATH` before importing. Individual objective acceptance criteria become research requirements.

Each investigation is described by a research brief (YAML; see `config/pipeline-brief.example.yaml`): project, question, criteria, required languages, jurisdiction, source permissions, known URLs, limits, optional role models and, for a programme, its child investigations. The limits apply to one run: `max_usd` and `max_active_seconds`, plus ceilings on rounds, model dispatches, searches, fetches, queries and documents per round and link depth, with a fraction of USD and time reserved for the report. A child investigation runs within an allocation taken from its programme's limits, and only after a person authorises it. Active time excludes the time a programme waits for its child. A call without a receipt is charged at its admission bound, never as zero.

Model profiles live in `config/` and `config/execution-profiles/`; the configuration's `agents` section gives the default model for each pipeline role, and a brief may override it. The other strategic sections of the configuration (`limits`, `workflow`, `acquisition.question_driven` and most of `research`) still validate but no longer govern execution.

The brief's source policy (permitted and denied hosts, optionally the project's reviewed acquisition permissions) decides what may be fetched, retained and quoted. Discovery may find pages on any domain, but an unknown domain gains no permission to retain evidence. Access, processing, quotation, original retention and redistribution remain distinct. robots.txt, URL, DNS and redirect protections are enforced.

The historical `enabled`/`processing_version` and GPT Researcher configuration fields remain decodable for historical ledger/snapshot exports. They do not select a production execution route.

## Results and approvals

```sh
uv run research-engine run status RUN_ID
uv run research-engine investigation list PROJECT_ID
uv run research-engine budget summary PROJECT_ID --run-id RUN_ID --details
uv run research-engine export PROJECT_ID --format json --output results/project.json
```

A pipeline run writes its deliverables itself when it ends, under `ARE_ARTIFACT_DIR/pipeline/`: `RUN_ID.md` (the report: findings with evidence labels and citations, limitations and outstanding research), `RUN_ID.dossier.md` (stop reason, spending and counts, child executions, planning, searches, unused sources and work left) and, for a programme, `RUN_ID.summary.md`. `pipeline run` prints the report's path. `export PROJECT_ID` exports the project register, evidence, history and usage without any model call; `--redistribution` applies the reviewed external-export restrictions.

`run export-research RUN_ID` belongs to the retired controller: it exports a historical run's saved report, claims, evidence and receipts. For a pipeline run it exports only operation receipts, configuration and spending, and its report file states that no narrative is available.

`--allow-paid` is an explicit spending opt-in, not a budget increase or automatic premium-model approval; premium profiles need `--approve-model`. A child investigation runs only after `investigation approve` or `investigation authorise` with its own amount. `run cancel RUN_ID` cancels an unfinished run (and a waiting programme's child); its unsettled calls are charged at their bounds, and a driver still running stops before its next call. Business decisions still require human approval; research-only execution does not run commercial analysis. Project documents remain available through the `documents` commands. See [the CLI reference](docs/cli.md).

## Research management dashboard

`make dashboard` serves a local web dashboard on `127.0.0.1:8000`, and `make worker` executes the jobs it queues. It reads projects, investigations, evidence, documents, runs and recorded resource use. A person can draft and approve plans, then submit bounded executions under explicit spending authority. Plan approval never authorises spending, and the worker never retries paid work. See [the dashboard guide](docs/dashboard.md).

## History

Code and incident tooling from before the controller replacement remain at git tag `pre-replacement` (`legacy/`). `docs/canonical-engine.md`, `docs/planning-and-strategy.md`, `docs/workflow.md` and `projects/m3-clean-acceptance/` describe the retired controller and its acceptance procedure as they were; their records stay readable and exportable.

[Project storage and private fixture setup](docs/project-layout.md) · [Accounting and its limits](docs/budget-accounting.md#pipeline-runs-and-reconciliation-limits)
