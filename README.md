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

Set `OPENAI_API_KEY`, `OPENROUTER_API_KEY` and `TAVILY_API_KEY` in `.env` as required by the profiles actually dispatched. Credentials are never included in configuration snapshots/logs. Provider endpoints stay isolated. Optional unused agents do not require a key at run startup. `models check --catalogue` performs unpaid catalogue GETs; it never runs inference.

`ARE_TEST_DATABASE_URL` enables PostgreSQL regressions against an isolated test database (see [testing](docs/testing.md)). Do not point the test variable at production. Tests use fake providers and fictional evidence; they do not establish research findings.

## Project and execution configuration

Project methodology, objectives, evidence criteria, source policies, background documents, decisions, deliverables and approval gates are configured through the project specification. Export its schema with `research-engine project schema`; validate it with `research-engine project validate PATH` before importing. Individual objective acceptance criteria become research requirements.

Model assignments and limits live in `config/` and `config/execution-profiles/`. The acquisition configuration controls languages, preferred/restricted source domains, original URLs, rounds, search/fetch/usable-source/passages limits, batching and cumulative calls. `question_driven.stages` limits **all physical attempts**, including repairs, and protects completion-stage capacity. Deadlines measure active processing time and exclude human-review waits. Monetary caps apply at project, run and investigation scope; missing usage stays explicitly unresolved, never silently zero.

Search plans receive existing access/processing/retention permissions. Discovery may remain open, but an unknown domain does not thereby gain permission to retain evidence. Access, processing, quotation, original retention and redistribution remain distinct. Only allowed text-bearing external documents consume the usable-source cap; rejected/empty/restricted downloads still count against separate fetch limits. URL/DNS/redirect protections remain enforced.

The historical `enabled`/`processing_version` and GPT Researcher configuration fields remain decodable for historical ledger/snapshot exports. They do not select a production execution route.

## Results and approvals

```sh
uv run research-engine run status RUN_ID
uv run research-engine run export-research RUN_ID --output results/REVIEW_NAME
uv run research-engine investigation list PROJECT_ID
uv run research-engine budget summary PROJECT_ID --run-id RUN_ID --details
```

The exported `research/research-report.md` contains the factual deliverable, supporting source references, evidence limitations and unresolved criteria; claims, evidence links, passages, source registries and diagnostics are exported separately. Export never invokes a writer. `--redistribution` applies the reviewed external-export restrictions.

`--allow-paid` is an explicit spending opt-in, not a budget increase or automatic premium-model approval; premium profiles need `--approve-model`. A child investigation runs only after `investigation approve` or `investigation authorise` with its own amount. `run cancel RUN_ID` stops an unfinished run. Business decisions still require human approval; research-only execution does not run commercial analysis. Project documents remain available through the `documents` commands. See [the CLI reference](docs/cli.md).

## Prepared factual benchmark

See `projects/canonical-ocean-tides/README.md` for the proposed $0.50 NOAA question, source checks, completion criteria and commands. No paid benchmark has been executed. Historical code and incident tooling were removed from `main`; they remain at git tag `pre-replacement` (`legacy/`). See `docs/canonical-engine.md` for the measured reduction and validation evidence.

[Project storage and private fixture setup](docs/project-layout.md) · [Clean end-to-end acceptance procedure](projects/m3-clean-acceptance/README.md)
