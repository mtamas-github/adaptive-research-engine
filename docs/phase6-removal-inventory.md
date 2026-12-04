# Phase 6 removal inventory

**Status:** Decisions approved; migration in progress. Nothing has been removed. | **Date:** 4 December 2026 | **Branch:** `controller-replacement`

The replacement controller is accepted operationally (plan §17). This inventory sorts the application outside `pipeline/` into four groups:

- obsolete factual orchestration, which Phase 6 can remove;
- what strategic research still needs;
- what historical exports need;
- what knowledge restoration needs.

Line counts are approximate. Today the application is about 25,900 lines: 22,100 outside `pipeline/` and 3,800 inside it.

## Decisions (approved 4 December 2026: 1(a), 2(a), and 3 deferred)

1. **Strategic task execution.** The strategic graph (`Engine._execute`, then `_task`) runs each research task through `EvidenceAcquisition.run`, the old factual controller. The old controller can be removed only after one of these:
   - **(a) Recommended:** `_task` calls `pipeline.run` with a brief built from the task. The strategic graph keeps its own planning, gate and synthesis, so the factual stack can be removed completely.
   - **(b)** Strategic research stays frozen and keeps the old controller. Then most of the factual stack stays too, and the ~12,000-line target is out of reach.
2. **Historical exports.** `run export-research` re-renders `canonical-v1` runs by rebuilding the old controller's state (`EvidenceAcquisition.restore`) and calling `render_answer_report`. Either:
   - **(a) Recommended:** export the saved reports, persisted evidence and history as they are, without re-rendering. Saved reports already stay in history.
   - **(b)** Keep a read-only restore-and-render path, which keeps about 3,000 lines of `acquisition`/`answers`.
3. **Shared dispatch.** Strategic stages dispatch through `Engine.agent` → `agent_request` → `Engine.operation`, the 900-line operation wrapper. It stays as long as strategic research keeps it. Moving strategic dispatch onto the pipeline's `Caller` and `Ledger` belongs to a later phase, not Phase 6.

## 1. Obsolete factual orchestration (remove)

These become removable under decisions 1(a) and 2(a).

| Component | Lines | Replaced by |
|---|---|---|
| `services/acquisition.py` (`EvidenceAcquisition`: run, restore, rounds, coverage) | 2,150 | `pipeline.loop` |
| `services/evidence.py` (extraction, verification, coverage processing, `restore_processing`) | 1,750 | `pipeline.extract`, `verify`, `assess` |
| `services/answers.py` (question reporter, `render_answer_report`) | 2,650 | `pipeline.write` |
| `services/search.py`, `search_plan.py` | 350 | `pipeline.discovery`, `plan` |
| `services/acquisition_resources.py` (stage budgets, reservations) | 350 | `pipeline.ledger` |
| `services/operation_exposure.py` (exposure bounds, contingency) | 220 | `Ledger` admission and settlement |
| `services/source_authority.py` | 220 | `pipeline.policy` |
| `services/acquisition_store.py`, except `document_text` (moves to `pipeline.corpus`) | 280 | `pipeline.corpus` |
| `services/run_diagnostics.py` | 260 | Run outcome and dossier |
| `agents/acquisition.py` (frozen investigation inputs) | 70 | Brief and fingerprint |
| `Engine.create_continuation`, `synthesize_only`, `_operation_preflight`, `_report_allocation`, `_protected_writer`, factual-critique handling in `_research_result` | ~1,100 | Execution modes; report reserve |
| CLI: `run synthesize`, `run continue`, `run completion`, `run diagnostics`, `plan repair`, `budget reconcile-generation`, `budget reconcile-search` | ~350 | `pipeline run` (modes, resume) |
| Config: `spending-stages.yaml`, `acquisition.question_driven` stage caps, incident and benchmark execution profiles (`m2-*`, `m3-*`, `benchmark*`) | n/a | Brief limits; profiles kept only as test fixtures |
| Tests of the removed paths (28 of the 45 legacy test files import them; about 8,600 test lines, some of which also cover kept code) | ~8,600 test lines at most | Pipeline unit and scenario tests |

The removal is about **10,000 application lines**. That leaves about 16,000. Reaching ~12,000 also needs decision 3: the strategic dispatch wrapper, `accounting` and `budgets` together are about 2,000 more lines.

## 2. Required for strategic research (keep)

| Component | Role |
|---|---|
| `workflow/engine.py`: graph (`load`, `schedule`, `execute`, `gate`, `finish`), `_strategic_stage`, `_strategic_synthesis`, `_request_review`, `invoke` | Strategic orchestration (frozen) |
| `Engine.agent`, `agent_request`, `operation` | Strategic dispatch, until decision 3 |
| `services/strategy.py`, `assessments.py`, `decisions.py`, `planning_context.py`, `tasks.py`, `domains.py`, `reviews.py` | Plans, tasks, decisions, reviews |
| `services/documentation.py`, `documentation_rendering.py`, `documentation_config.py` | Project documents |
| `services/accounting.py`, `budgets.py`, `reconciliation.py`, `providers/billing.py`, `providers/usage.py` | Strategic spend, budget commands, provider-usage reconciliation |
| LangGraph and the Postgres checkpointer | Strategic graph only (the pipeline does not use them) |
| `agents/schemas.py` | Strategic plan and completion schemas |
| CLI: `run start/resume/status/pause/cancel`, `plan`, `assessment`, `review`, `budget show/summary/adjust/provider-usage`, `documents`, `domain`, `task` | Strategic operation |

## 3. Required for historical exports (keep)

| Component | Role |
|---|---|
| `services/research_exports.py`, minus the re-render block if decision 2(a) | `run export-research` |
| `services/reporting.py` (`project_snapshot`, `publication_snapshot`, `row_dict`) | Snapshots for exports and documents |
| `services/documents.py` (`DocumentStore`) | Stored originals and artifacts |
| CLI `export`, `run export-research` | Exports |
| Database schema and historical rows | Untouched; no migration removes tables |

## 4. Required for knowledge restoration (keep)

The pipeline restores knowledge by reading persisted rows (claims, evidence, passages, documents) scoped to a project. It does not rebuild any controller state.

| Component | Role |
|---|---|
| `db/models.py`, `db/session.py`, migrations | Persisted knowledge |
| `services/importing.py` (`ProjectSpec`, including `acquisition_permissions`) | Project import; reviewed permissions for briefs |
| `services/knowledge.py` (`persist_source`, `passage_present`) | Source persistence; move into `pipeline.corpus` if only the pipeline uses it after removal |
| `scripts/replay_m3.py` (claim `requirement_ids` → criterion keys) | The tested route for bringing old-engine claims under a pipeline brief |
| Old `restore` paths (`EvidenceAcquisition.restore`, `evidence.restore_processing`) | **Not needed:** they rebuild old controller memory, not knowledge |

## 5. Shared, used by the pipeline (keep; move where noted)

| Component | Note |
|---|---|
| `services/retrieval.py` (`SafeRetriever`, `canonical_url`, `UnsafeURL`, `SourceTooLarge`) | URL safety and redirect validation |
| `services/document_text.py`, `acquisition_store.document_text` | Text normalisation; move `document_text` into the pipeline |
| `providers/openai.py`: `strict_schema` only | Move into `pipeline.adapters`; the rest stays for strategic dispatch |
| `agents/evidence.py`, `agents/answers.py` (narrative schema) | Extraction, verification and writer schemas |
| `acquisition_config.py` (`SourcePermission`), `config.py`, `config_base.py`, `project_config.py`, `contracts.py` | Configuration and permission rules |

## Migration status

| Step | Status |
|---|---|
| 2(a) Historical exports copy saved reports | **Done.** `export_research_run` no longer imports `EvidenceAcquisition`, `render_answer_report` or `Engine`. A saved consolidated synthesis still supersedes the attempts it lists. Checked on the two historical M3 runs in `research_m3replay_test`: both saved syntheses exported byte for byte, with no provider calls. |
| 1(a) Strategic tasks through `pipeline.run` | **Blocked on a design choice** (below). `_task` still calls `EvidenceAcquisition.run`. |
| Removal of group 1 | Not started. It waits until 1(a) passes regression tests. |

### Why 1(a) cannot be wired directly

The pipeline was built for one standalone investigation per project. Called from inside a strategic run, three of its rules collide with the strategic contract:

1. **One active run per project.** The database allows only one unfinished run per project (`uq_active_project_run`), and `Repository.open` supersedes any other. A pipeline run started by `_task` would cancel the strategic run that started it. The graph also runs a wave's tasks concurrently, so the tasks would cancel each other.
2. **Tasks per criterion.** `Corpus.criterion_tasks` creates one `pending` task per criterion. In a strategic project, the scheduler would pick these up as new work. `_research_result` would also find no evidence, because it reads claims by the strategic task's id.
3. **Settlement.** The pipeline settles each dispatch in `usage` itself. The strategic `_settle` then settles the task's reservation from the task's executions. Unless the two are joined, spend is either counted twice or not counted against the task.

Changing strategic orchestration is out of scope, so the pipeline has to adapt. Options are listed in the hand-back to the reviewer.

## Order of work, once the decisions are made

1. Route `_task` to `pipeline.run` (1a) and make the export copy-only (2a), with tests.
2. Delete group 1 and its tests, and move the shared helpers in group 5.
3. Run `make check`, and check that a historical export of the M3 project still produces its saved reports.
