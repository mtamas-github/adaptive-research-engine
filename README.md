# Adaptive Research Engine

Persistent question-driven research with PostgreSQL, explicit source permissions, retained original passages, independent verification, financial receipts and human approvals.

## Canonical execution

Every new investigation uses `EvidenceAcquisition.run`: acquire approved known originals first (otherwise use bounded initial question assessment) → extract by persistent passage IDs → independently verify selected evidence → assess/reassess answers → acquire targeted evidence for material gaps while useful → persist accumulated factual findings → bounded factual criticism → factual research synthesis. Exhaustive document processing and criticism are never prerequisites for an answer. Resource-limited work produces a labelled partial report, with exact unresolved requirements and deferred work.

`services/evidence.py` contains the single extraction and verification implementations. `services/answers.py` contains question assessment, factual synthesis through the existing `acquisition_writer` role, and citation-validated rendering. Coverage controls research sufficiency; synthesis independently consolidates all materially relevant admissible knowledge across linked attempts. `Engine.operation` owns physical provider dispatch guards, bounded transport retries, at most two semantic corrections, receipts, rejected responses and recovery. Adapters perform one physical provider attempt. Source-level security/permission rejections stay explicit retrieval outcomes; database/provenance errors remain failures.

New execution and ordinary checkpoint recovery use this same controller and frozen `canonical-v1` inputs. Complete receipts are reused; an uncertain dispatched operation without a validated result remains blocked for reconciliation. Historical protocols are readable/exportable but cannot resume through this controller.

## Installation and unpaid checks

```sh
uv sync --locked
docker compose up -d --wait
uv run research-engine db init
make check
uv run research-engine doctor --profile balanced
```

Set `OPENAI_API_KEY`, `OPENROUTER_API_KEY` and `TAVILY_API_KEY` in `.env` as required by the profiles actually dispatched. Credentials are never included in configuration snapshots/logs. Provider endpoints stay isolated. Optional unused agents do not require a key at run startup. `models check --catalogue` performs unpaid catalogue GETs; it never runs inference.

`ARE_TEST_DATABASE_URL` enables PostgreSQL regressions against an isolated test database. The `live` test additionally requires `ARE_RUN_PAID_TESTS=1`; it is skipped by default. Do not point the test variable at production. Tests use fake providers and fictional evidence; they do not establish research findings.

## Project and execution configuration

Project methodology, objectives, evidence criteria, source policies, background documents, decisions, deliverables and approval gates are configured through the project specification. Export its schema with `research-engine project schema`; validate it with `research-engine project validate PATH` before importing. Broad projects can retain approved Director planning; a narrow fixed question can explicitly use `planning.enabled: false` and `objectives_as_tasks: true`. Individual objective acceptance criteria become research requirements.

Model assignments and limits live in `config/` and `config/execution-profiles/`. The acquisition configuration controls languages, preferred/restricted source domains, original URLs, rounds, search/fetch/usable-source/passages limits, batching and cumulative calls. `question_driven.stages` limits **all physical attempts**, including repairs, and protects completion-stage capacity. Deadlines measure active processing time and exclude human-review waits. Monetary caps apply at project, run and investigation scope; missing usage stays explicitly unresolved, never silently zero.

Search plans receive existing access/processing/retention permissions. Discovery may remain open, but an unknown domain does not thereby gain permission to retain evidence. Access, processing, quotation, original retention and redistribution remain distinct. Only allowed text-bearing external documents consume the usable-source cap; rejected/empty/restricted downloads still count against separate fetch limits. URL/DNS/redirect protections remain enforced.

The historical `enabled`/`processing_version` and GPT Researcher configuration fields remain decodable for historical ledger/snapshot exports. They do not select a production execution route.

## Results and human review

```sh
uv run research-engine run status RUN_ID
uv run research-engine run diagnostics RUN_ID
uv run research-engine run export-research RUN_ID --output results/REVIEW_NAME
uv run research-engine review list PROJECT_ID
uv run research-engine budget summary PROJECT_ID --run-id RUN_ID --details
```

The main `research/research-report.md` contains the current consolidated factual deliverable, supporting source references, evidence limitations and unresolved questions. Detailed claims, evidence links, passages, source registries, execution receipts and diagnostics are exported separately. Historical attempt reports remain in a separate history inventory. Export never invokes a writer; it validates and renders persisted synthesis. `--redistribution` applies the reviewed external-export restrictions. A missing current artifact is reported rather than substituted or reconstructed.

Individual investigation documents, affected living domain documents and versioned milestone documents remain available through `documents` commands and project-specific templates/policies. Business decisions still require human approval; research-only execution does not run commercial analysis.

Live starts/resumes require `--allow-paid`. It is an explicit CLI spending opt-in, not a budget increase or automatic premium-model approval. Premium assignments still require their separate explicit approval. Ordinary resume uses the recorded configuration:

```sh
uv run research-engine run resume RUN_ID --allow-paid
```

A reviewed continuation uses the same controller and native linked retry. While a canonical run is at factual review, `run continue RUN_ID --profile PROFILE --passages MANIFEST.json --allocation REMAINING_ALLOCATION --note REASON` prepares it without dispatch. The manifest identifies the run, `core_passages` with `passage_id`, and optional `reuse_without_repeating_successful_operations.header_and_year_passages` and `verified_evidence_ids`. Only cumulative call/task/wave/time ceilings may change; monetary limits, models, methodology and source permissions stay frozen. Preparation requests further investigation through the existing review mechanism, preserves the old outcome and counters, and records the original configuration. The allocation must fit the available project/run funds and is reserved only at ordinary dispatch. By default, continuation permits retained evidence only. The explicit `--allow-acquisition` option permits adaptive acquisition under the original frozen research specification and remaining cumulative limits; it grants no new source permissions. In either case selected retained passages are processed first, completed operations/verdicts are reused, and unselected material stays pending. Start only with the ordinary paid `run resume` command above.

Extraction distinguishes main passages from explicitly referenceable adjacent originals. Both require retained, permitted, hash-bound provenance and normal independent verification; citing adjacent material never marks it fully processed. Semantic corrections target rejected items, preserve accepted items, and fit the existing context limit with compact feedback. Local context failures retain actionable diagnostics and preserve valid provisional items without granting completion or verification credit. Historical rejected outputs remain governed by their original reference contract.

## Factual synthesis of settled research

For an existing settled canonical investigation, prepare a separately accounted report without reopening research:

```sh
uv run research-engine run synthesize RUN_ID --task-id TASK_ID \
  --model-profile terra_medium --max-output-tokens 8192 --max-context-chars 60000 \
  --allocation 0.12 --report-cost-limit 0.12 --output report-proposal.json
```

Preparation makes no provider calls, reservations or database changes. It returns the exact packed requests, conservative standard-rate estimate, resource blockers and a proposal hash. The allocation and optional report-stage ceiling are proposals, not a project budget increase. After explicit approval, repeat the same command with `--proposal-hash HASH --allow-paid`. The existing operation boundary reserves and settles only the new report operation under a unique ledger key. Original research settlements, evidence statuses, configuration snapshots, counters and pending reviews remain intact. The report-stage, cumulative model-call and active-time limits still apply. No search, retrieval, extraction, verification or coverage reassessment is performed.

The writer sees compact claims and a deduplicated source index rather than original excerpts or repeated verifier rationales. Structured sections distinguish verified facts, supported inferences, provisional findings and verified conflicts. Each material input is represented, merged through explicit duplicate mappings, or excluded with a reason in `technical/factual-synthesis.json`. Recorded coverage observations can be qualified by cited findings without approving completion. Large corpora use bounded groups; unavailable writer capacity retains the remaining material in a clearly labelled factual fallback rather than silently dropping it. Current synthesis replaces linked attempt reports only in the main deliverable; immutable reports remain in history.

## Prepared factual benchmark

See `projects/canonical-ocean-tides/README.md` for the proposed $0.50 NOAA question, source checks, completion criteria and commands. No paid benchmark has been executed. Historical code and incident tooling were removed from `main`; they remain at git tag `pre-replacement` (`legacy/`). See `docs/canonical-engine.md` for the measured reduction and validation evidence.

[Project storage and private fixture setup](docs/project-layout.md) · [Clean end-to-end acceptance procedure](projects/m3-clean-acceptance/README.md)
