# Phase 6 removal inventory

**Status:** Complete. The obsolete factual controller is removed. | **Date:** 4 December 2026 | **Branch:** `controller-replacement`

Phase 6 was completed before factual research acceptance, by the reviewer's decision. No paid call was made. The production database was checked before and after and is unchanged.

## Decisions (approved 4 December 2026)

1. **(a) Strategic tasks run through the pipeline.** The strategic graph keeps its own planning, scheduling, gate and synthesis.
2. **(a) Historical exports copy saved reports.** No report is regenerated.
3. **Strategic dispatch stays.** `Engine.agent`, `agent_request` and `operation` remain, with LangGraph and the checkpointer. Moving them onto the pipeline's `Caller` and `Ledger` is a later phase.

## Order of work and results

| Step | Commit | Result |
|---|---|---|
| Export copies saved reports | `555600d` | `export_research_run` no longer rebuilds controller state. The two historical M3 runs in `research_m3replay_test` export their saved syntheses byte for byte, before and after removal. |
| Strategic tasks through the pipeline | `5fd1231` | `Engine._task` runs each task attempt as a pipeline investigation. Regression tests: `tests/pipeline/test_strategic_tasks.py`. |
| Removal | the removal commit | The factual controller and its tests are deleted. `make check`: ruff, mypy, 242 passed, 1 skipped. |

## How a strategic task now runs (`workflow/investigation.py`)

A task attempt is one investigation inside the strategic run (`pipeline.repository.Scope`). The project may have only one active run, the strategic one, so the investigation creates no run row.

- **Brief:**
  - The question is the task text.
  - The criteria are the task's evidence requirements (`req-1` …), or its completion criteria when it has none.
  - Languages, jurisdictions, restricted domains and known originals come from the project scope over the configured scope.
  - Sources are the project's reviewed permissions over the configured ones; only trusted rules apply.
- **Limits:**
  - The USD ceiling is the attempt's reservation.
  - The time ceiling is `research.timeout`.
  - Rounds, searches, fetches and model calls come from `acquisition`.
- **Records:**
  - Dispatches, usage, documents, verdicts, denials and assessments carry the strategic run, the task and an investigation id.
  - Claims belong to the strategic task, so no per-criterion tasks are created.
  - The investigation's own state (round, carried queries, outcome) is kept on the task under `investigation`. A resume of the same attempt continues it.
- **Result:**
  - The graph receives completion, coverage and technical failure in the shape it already read.
  - The report is saved as the task's `acquisition_outcome` artifact.
  - Complete means every criterion is answered on current evidence with no integrity review. A provider refusal (401/402/403) is a technical failure.
- **Spend:**
  - The pipeline writes one usage row per dispatch.
  - Settlement books that spend on the project, run and task budgets and releases the reservation, with a zero-cost closing row. Each dispatch is counted once.
- **Concurrency:** investigations of one project run one at a time, because the pipeline's extraction and verification queues are project-wide.

**Remaining limitations** (recorded 4 December 2026; accepted by the reviewer and not to be addressed before factual research acceptance is complete):

1. **Sequential investigations.** A strategic wave's tasks run one after another within a project, not concurrently, because the pipeline's extraction and verification queues are project-wide.
2. **No imported-document background.** Imported project documents are no longer included as background input for a task.
3. **No separate critique stage.** Task results carry an empty `factual_critique`.
4. **Live strategic execution unvalidated.** The strategic path through the pipeline is tested only with fake model, search and fetch boundaries.

## Removed

| Component | Lines |
|---|---|
| `services/acquisition.py` (`EvidenceAcquisition`) | 2,152 |
| `services/evidence.py` | 1,749 |
| `services/answers.py` | 2,655 |
| `services/search.py`, `search_plan.py` | 351 |
| `services/acquisition_resources.py` | 347 |
| `services/source_authority.py` | 220 |
| `services/acquisition_store.py` (`document_text` moved to `services/document_text.py`) | 310 |
| `agents/acquisition.py` (`SearchQuery` moved to `agents/answers.py`) | 69 |
| `Engine.create_continuation`, `synthesize_only`, `_protected_writer`, `_report_allocation`; factual branches of `operation` and `_operation_preflight` | ~1,050 |
| CLI `run synthesize`, `run continue` | ~150 |
| 29 legacy test files of the removed paths and one helper (this commit), and the old end-to-end controller test (`5fd1231`) | ~8,000 test lines |

**Application code:** 26,000 → 17,550 lines (the pipeline is 4,100 of them). **Tests:** 14,300 → 6,250 lines.

`Engine.operation` and its preflight keep exactly the checks that strategic dispatch reaches. Director and synthesis calls carry no task, so every task-scoped and `acquisition_*` branch was unreachable. The research-only scope check, run state, time, model-call ceiling, unreconciled exposure, worst-case cost and downstream reserve are unchanged. Ten of the wrapper's tests were kept and pass (`tests/test_canonical_operations.py`).

## Listed as removable but kept, and why

| Component | Reason |
|---|---|
| `services/operation_exposure.py` | Used by the strategic dispatch wrapper and by `accounting`. Goes with decision 3. |
| `services/run_diagnostics.py`, CLI `run diagnostics` | `run start` and `run resume` print failures through it. Read-only. |
| CLI `plan repair` | Strategic: it submits a plan repair for review (`strategy.submit_repair`). |
| CLI `run completion`, `budget reconcile-generation`, `budget reconcile-search` | Read or reconcile persisted records; no removed code. |
| `acquisition_resources_config.py`, `acquisition.question_driven` | Schema only. Historical run settings must still validate, so a resumed run's configuration check is unchanged. |
| `config/spending-stages.yaml`, execution profiles | Configuration files; not read by the removed code paths. Left for a separate clean-up. |
| `agents/evidence.py`, `agents/answers.py` | Pipeline extraction, verification and writer schemas; the wrapper's reference packing. |

## Kept (unchanged from the inventory)

- **Strategic research:** the graph, `_strategic_stage`, `_strategic_synthesis`, reviews, plans, tasks, decisions, documentation, accounting, budgets and the strategic CLI.
- **Exports:** `research_exports` (copy-only), `reporting`, `documents`, CLI `export` and `run export-research`. Historical rows are untouched.
- **Restoration:** persisted knowledge only, through the pipeline's project-scoped reads; `scripts/replay_m3.py`.
- **Shared:** `retrieval`, `document_text`, `providers/openai`, configuration and permission rules.

## Status

The controller replacement and clean-up are complete. No further architectural change or code-size reduction is planned. Work returns to factual research acceptance (plan §17, §18), which remains open.
