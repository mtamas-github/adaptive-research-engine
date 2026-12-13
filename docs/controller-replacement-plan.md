# Controller replacement plan

**Status:** Revised for review before phase 1 | **Date:** 4 December 2026 | **Baseline:** tag `pre-replacement` (`dd573eb`)
**Scope:** Factual research only. Strategic planning stays frozen. The existing engine, schema and historical records stay untouched until the replacement passes acceptance.

---

## 1. The goal

Turn a research question and its criteria into a **useful, evidence-backed report**, unattended, within a known budget.

Everything in this plan serves that sentence. A component that does not help find evidence, check it, decide what to do next or write the report does not belong in the factual path.

### What success means

A run is judged on three separate dimensions (§9):

| Dimension | Question |
|---|---|
| Operational | Did it stop correctly, account for every dispatch and deliver a report without manual help? |
| Substantive | Did it establish useful, relevant facts that materially answer the question? |
| Reporting | Does the report state those facts accurately and coherently, with traceable evidence, qualifications and genuine gaps? |

An honest no-evidence report shows graceful failure. It never passes substantive acceptance. Structural validation alone never establishes research quality.

---

## 2. Why replace

The individual parts mostly work (retrieval, permissions, passage storage, extraction, verification, statement validation). Live runs failed because of how they were wired together:

| Cause | Consequence |
|---|---|
| Nearly every error type subclasses `ValueError` | Handlers catch the wrong failures (E14, R01, M09) |
| `Engine.operation` is 896 lines with stage-specific branches | A fix for one stage breaks another |
| `EvidenceAcquisition.run` is ~770 lines over a 16-key dict and ~20 stop strings | Untraceable paths, such as R09 |
| Budget guards raised inside provider adapters | Each adapter must know every guard type |
| Every outcome ends in `review / human_review_required` | Success, partial and crash look identical |
| Tests patch the functions whose interaction fails | Green suite, failing live runs |

**R09 diagnosed:** the financing run assessed one of six criteria first, that call proposed no queries, and the loop stopped before any search. The other five criteria were assessed afterwards and produced four good queries that were thrown away.

---

## 3. Simplifying rules

1. **The database is the work queue.** Pending work (unprocessed passages, unverified links) is read from persisted rows, not tracked in loop state. Loop state is only: round number, carried queries, latest assessment.
2. **One loop, fixed action order.** No action planner, no frontiers, no priority queues.
3. **Searching never depends on the model offering queries.** Required languages always produce queries.
4. **Persist, then reload, then report.** The report is written from the database, never from an in-memory corpus.
5. **The caller knows nothing about stages.** No `if role == ...`, no trimming, no deadlines inside it.
6. **Typed errors outside `ValueError`.** `except Exception` only at the top-level boundary.
7. **Global ceilings, no per-stage budgets.** A protected report reserve is the only partition.
8. **Tests fake only model, search and fetch.** Patching pipeline internals fails CI.
9. **Size targets:** about 3,500 lines for the pipeline, about 12,000 for the application after removal, functions around 80 lines. They are targets for simplicity, not reasons to add abstractions.

---

## 4. The workflow

### 4.1 Execution modes

The mode is part of the brief and its fingerprint, so a resume cannot change it.

| Action | Full research | Retained-only | Synthesis-only |
|---|---|---|---|
| Plan discovery | ✓ | | |
| Search | ✓ | | |
| Fetch | ✓ | | |
| Extract | ✓ | ✓ | |
| Verify | ✓ | ✓ | |
| Assess | ✓ | ✓ | |
| Write | ✓ | ✓ | ✓ |

Lifecycle is separate from mode. A run is **new** (no `run_id`) or **resumed** (existing `run_id`, same fingerprint). A new run in a project that already has knowledge starts from that knowledge and does not repeat its earlier queries. Resuming a finished run returns its stored outcome with no dispatch.

Synthesis-only never reassesses. If the latest assessment does not match the current corpus, the affected criteria are reported as stale.

### 4.2 One round

```text
1. Process retained work   extract unprocessed passages relevant to unresolved criteria;
                           verify every pending link
2. Acquire (full only)     queries = carried queries + required-language queries, minus already run;
                           search → fetch permitted results → record denials → process as in step 1
3. Assess                  only if step 1 or 2 added knowledge
4. Save round              round number, assessment, next queries
```

Re-reading passages that were already processed is never an action.

### 4.3 When to stop

| Stop reason | Condition |
|---|---|
| `ANSWERED` | Every criterion answered and methodology obligations met |
| `NO_USEFUL_ACTION` | A round did nothing: no pending work, no new query to run |
| `MAX_ROUNDS` | Round ceiling reached |
| `RESOURCE_LIMIT` | Admission refused (USD, time or a count ceiling) |
| `PROVIDER_UNAVAILABLE` | Model or search still failing after transport retries |
| `INTEGRITY_FAILURE` | Hash, provenance or permission breach; affected material quarantined |
| `REPORT_ONLY` | Synthesis-only mode |

A round that ran searches but found nothing new skips assessment. The next round has no new queries left, so the run stops with `NO_USEFUL_ACTION`. That keeps fruitless rounds bounded without a separate progress tracker.

### 4.4 Controller

```python
async def run(brief: Brief, deps: Deps, *, run_id: UUID | None = None) -> RunOutcome:
    run = await repo.open(brief, run_id)          # resume needs the same fingerprint, else ConfigError
    if run.finished:
        return run.outcome                        # idempotent, no dispatch
    caller = Caller(deps.model, Ledger.restore(brief.limits, run), repo, run)

    stop = await research(brief, run, caller, deps)

    assessment = await repo.latest_assessment(run)   # last trustworthy, possibly stale-marked
    await repo.save_outcome(run, stop, assessment)   # persisted before the writer runs
    corpus = await repo.load_admissible(brief)       # reloaded, never in-memory
    report = await write(brief, corpus, assessment, caller)
    return await repo.finish(run, report)


async def research(brief, run, caller, deps) -> StopReason:
    if brief.mode is Mode.SYNTHESIS_ONLY:
        return StopReason.REPORT_ONLY
    try:
        queries = run.carried_queries
        if brief.mode is Mode.FULL and run.round == 0:
            queries = await plan(brief, caller)                      # inside the failure boundary
        for round_no in range(run.round + 1, brief.limits.max_rounds + 1):
            acted, learned = await process_retained(brief, caller)
            if brief.mode is Mode.FULL:
                queries = await repo.unattempted(brief, queries + required_language_queries(brief))
                if queries:
                    await acquire(queries, brief, deps, caller.ledger)
                    _, more = await process_retained(brief, caller)
                    acted, learned = True, learned or more
            if not acted:
                return StopReason.NO_USEFUL_ACTION
            if learned:
                assessment = await assess(brief, caller)
                queries = assessment.next_queries if brief.mode is Mode.FULL else []
                await repo.save_round(run, round_no, assessment, queries)
                if assessment.complete:
                    return StopReason.ANSWERED
            else:
                queries = []
                await repo.save_round(run, round_no, None, queries)
        return StopReason.MAX_ROUNDS
    except ResourceLimit:
        return StopReason.RESOURCE_LIMIT
    except ProviderUnavailable:
        return StopReason.PROVIDER_UNAVAILABLE
    except IntegrityViolation as breach:
        await repo.quarantine(breach.affected)
        return StopReason.INTEGRITY_FAILURE
```

`write` never raises an engine error. It degrades in this order: narrative, partial narrative, cited fallback, no-evidence report. A no-evidence report needs no model call. Only `INTEGRITY_FAILURE` opens a human review.

---

## 5. Component contracts

### 5.1 Caller (replaces `Engine.operation`)

```python
async def call(role: Role, request: Request, schema: type[S], validate: Validator[S]) -> CallResult[S]
```

- **Identity:** project-scoped hash of role, effective model settings (model, temperature, reasoning effort, max output tokens), prompt hash, schema hash, source-policy hash and the canonical request including its reference bindings. A completed identity returns its stored result with no dispatch, in any run of the project.
- **Every physical attempt is admitted first:** the first try, each transport retry and the correction.
- **Retries:** only `ProviderError.retryable` (429, 503, timeouts), up to `profile.retries`, each a separate dispatch row. Then `ProviderUnavailable`.
- **One correction** when the output does not parse, or parses with zero accepted and some rejected items. Partial acceptance is kept without correction. Still unusable: `ModelOutputInvalid`.
- **Interrupted dispatch** (started, no receipt): charged at its admission bound, never free. It is dispatched again only if that charge plus the new bound pass admission; otherwise `RESOURCE_LIMIT`.
- **Not in the caller:** role branches, context trimming, deadline reserves, reference packing (stages pack and pass bindings), catching `ValueError`.
- A request over the profile's context size is a stage bug: `ConfigError`.

### 5.2 Ledger (replaces stage budgets, reservations, exposure and contingency layers)

- **Global ceilings:** USD, active seconds, model dispatches, searches, fetches. Rounds are counted by the loop. Context and document sizes are input validation in profiles and retrieval, not ledger state.
- **Report reserve:** a fraction of USD and time plus a number of model dispatches. Research admission cannot use it; report admission can use the whole ceiling.
- **Admission:** `spent + charged exposure + bound ≤ allowance` for each ceiling. Bound = conservative input estimate from UTF-8 bytes plus `max_output_tokens`, at profile prices.
- **Settlement:** append-only dispatch rows, idempotent by dispatch ID. Unknown usage is charged at the bound.
- **Active time:** measured only while the run executes, so time between crash and resume is not counted.

### 5.3 Assessment

- **One logical assessment per round** covering all criteria. It may use several dispatches.
- **Action-driven (amended in phase 5):** every round that did work is assessed, even with no verified evidence yet. The request also carries a discovery summary: searches run and their result counts, documents retained, passages not extracted, refused hosts and permitted publishers. The assessor uses it only to plan the next searches. It is never evidence: a criterion state that cites no verified link is unanswered. The run stops when a round has nothing left to do, every criterion is answered, or a limit is reached.
- **Evidence selection is one pure function:** per criterion, all opposing evidence, then supporting evidence spread across distinct documents up to a cap, plus open gaps and qualifications.
- **Too large:** split criteria into groups, one dispatch each. A criterion that cannot fit alone is not sent; it keeps its previous state marked stale and the packing failure is recorded.
- **Missing criteria in a response:** they keep their previous state marked stale, with no extra call. Criteria are never dropped.
- **Deterministic after the call:** references exist; `disconfirmation_examined` is false when no original text was supplied; methodology obligations (required languages searched) and combined completion are derived in code.
- **Progress** is a status change or new verified evidence from a new document. Extra citations or new wording are not progress.

### 5.4 Writer

- Writes from the reloaded corpus in one call when everything fits. Otherwise it writes one group per criterion, and each group sees what earlier groups already stated.
- Statements are validated individually; invalid ones are dropped and counted.
- Opposing-only evidence can never support an affirmative statement.
- A criterion group that cannot fit, or a writer that fails, falls back to the cited deterministic rendering for that material.

### 5.5 Errors and outcome

```text
EngineError
├── ConfigError            invalid brief, mode change on resume, oversized request
├── ResourceLimit          BudgetLimit, TimeLimit, CountLimit
├── ProviderError          one failed physical call (adapters raise it)
├── ProviderUnavailable    retries exhausted
├── ModelOutputInvalid     unusable after the correction
└── IntegrityViolation     fail closed for affected material
```

`RunOutcome` carries: mode, stop reason, per-criterion state (with stale flag), report kind and text, counts (rounds, searches, fetches, documents, verified links, dispatches, rejected statements), pending work left (unprocessed passages, unverified links), spend, charged exposure, and a review reason only for integrity failures. The CLI prints it as one block.

---

## 6. What is removed and what is kept

| Removed from the factual path | Replaced by |
|---|---|
| `Engine.operation`, `_operation_preflight`, observer callback | Caller + Ledger |
| `EvidenceAcquisition.run` / `restore` and its dict state | One loop; database as queue |
| Coverage phases, reuse signatures, correction reserves | One logical assessment per round |
| `create_continuation`, `synthesize_only`, reviewed manifests, "settled at rest" prerequisite | Execution modes |
| Stage budgets, reservations, exposure bounds, contingency | Global ceilings + report reserve |
| LangGraph checkpoints and interrupts | Round rows + idempotent call identities |
| Default human review after every run | Review only on integrity failure |
| Incident and benchmark execution profiles | Test fixtures where needed |

**Kept:** SafeRetriever and URL safety, source permission rules (moved behind `SourcePolicy`), redirect-chain validation (R04), document text and passage storage, request-local references, extraction and verification schemas and rules, statement validation, provider adapters (one physical call each), the database schema.

---

## 7. Defect coverage

| Defect | How the design handles it | Scenario |
|---|---|---|
| R09 | Required-language queries; one assessment covers all criteria | Cold start |
| E14, R01, M09 | Typed errors; packing failures degrade per criterion | Packing failure; opposing-only |
| M04, M10 (48 coverage calls) | One logical assessment per round; assess only if learned | Happy path; zero results |
| M11, E15 | Append-only dispatches; every attempt admitted; idempotent settlement | Retry refused; interrupted dispatch |
| R03, R05, R08 | Report reserve in USD, time and dispatches; writer degrades | Budget limit; retry refused |
| M13, B07 | Modes instead of lifecycle prerequisites | Retained-only; synthesis-only |
| M03, E13 | Balanced selection per criterion | Source balance |
| M12, M07 | Request-local references in every stage | Covered by every scenario |
| R04 | Redirect chain validated against policy | Redirect to denied host |
| M08, R07 | Writer groups by criterion and sees prior statements | Live reporting acceptance |
| R02, B02, B03 | Deterministic post-assessment rules | Unit tests in phase 3 |

---

## 8. Scenario tests

All scenarios run the production loop against the disposable `research_test` database with fakes only at model, search and fetch. They are strict xfail until phase 3.

| File | Scenarios |
|---|---|
| `test_research_workflow.py` | Cold start without model queries · answered in one round · retained work continues with no new queries · zero results stop without repeats · source balance across criteria · opposing-only evidence |
| `test_execution_modes.py` | Retained-only: no acquisition · synthesis-only: writer only · resume after a crash in each stage · resume with a changed brief is refused · resuming a finished run dispatches nothing |
| `test_failure_reporting.py` | Budget limit keeps report · limit during verification keeps persisted verdicts · report uses persisted knowledge after provider failure · writer failure keeps the research outcome · writer invalid twice → fallback · invalid statements dropped individually · assessment split when too large · packing failure marks criterion stale and still reports · missing criterion stays stale · search unavailable · time limit before any dispatch |
| `test_accounting_and_safety.py` | Rate limit retried as a separate dispatch · retry refused by admission · correction refused by admission · interrupted dispatch charged and settled once · denied host never fetched · redirect to denied host not retained · tampered material fails closed · project isolation |

Plus `test_pipeline_fakes.py` (the fakes and contract types, no database) and `test_no_internal_patching.py` (the patching guard).

---

## 9. Live acceptance

Two unattended live runs, each with a USD ceiling of $2:

1. **A question permitted sources can answer** (fresh M3: Hungarian crop yields and drought). Must pass all three dimensions.
2. **The financing question.** Must pass operational and reporting acceptance. Substantive acceptance is judged honestly: the current source rules exclude OTP, MFB, AVHGA, Garantiqa and KAVOSZ, so a thin answer may be a policy limit, not a code failure. Widening permissions is a policy decision outside this plan.

Before each run, the reviewer writes a short rubric of the facts a competent answer must establish from permitted sources. The system never sees it.

| Dimension | Pass when |
|---|---|
| Operational | Correct stop reason; every dispatch reconciled; no unexplained exposure; report delivered; no manual step; searches ran in every required language |
| Substantive | The rubric's material facts are established from retained, verified originals |
| Reporting | Statements trace to passages; qualifications and genuine gaps preserved; no contradictory or repeated sections |

---

## 10. Phases

| Phase | Work | Gate |
|---|---|---|
| 0 ✓ | Branch, tag, legacy removal, test database, contracts, scenarios | Done (§12) |
| 0b ✓ | This revision: modes, ceilings, persistence order, assessment rules, scenarios | Approved |
| 1 ✓ | `errors`, `outcome`, `ledger`, `caller`, `repository` | Unit tests for admission, retries, correction, identity, settlement |
| 2 ✓ | `policy`, `search`, `fetch`, `extract`, `verify` adapted from kept code | Stage tests with boundary fakes |
| 3 ✓ | `plan`, `assess`, `write`, `loop`; CLI command beside the old one | All scenarios pass |
| 4 ✓ | Offline: replay the M3 corpus through the writer; check accounting | Reconciled spend; no repeated statements |
| 5 (operational ✓) | Live acceptance (§9) | Controller accepted operationally; substantive and reporting acceptance open (§17) |
| 6 ✓ | Strategic tasks through the pipeline; copy-only exports; remove the old controller and coverage subsystem (§19) | Suite green; application 26,000 → 17,550 lines; strategic dispatch wrapper kept by decision |

---

## 11. Decisions (approved 4 December 2026)

1. LangGraph is dropped from the factual path.
2. Per-stage budgets are removed; global ceilings plus a report reserve remain.
3. Strategic mode stays frozen until factual acceptance passes.
4. An interrupted dispatch is charged at its bound and dispatched again only if admission still passes.
5. Execution modes are explicit and frozen in the brief.

### Compliance with the eight architectural corrections

| # | Correction | Where | Interfaces | Scenarios |
|---|---|---|---|---|
| 1 | Action-driven loop | §4.2–4.4 | `loop.research`, `repo` pending-work reads | Retained work with no queries; cold start; zero results |
| 2 | Explicit modes | §4.1 | `Brief.mode`, `Mode.permits` | Retained-only; synthesis-only; changed brief |
| 3 | Persist and reload before reporting | §4.4 | `repo.save_outcome`, `repo.load_admissible` | Limit during verification; persisted knowledge after provider failure; writer failure |
| 4 | Admission and accounting per dispatch | §5.1–5.2 | `Caller.call`, `Ledger` | Retry refused; correction refused; interrupted dispatch; rate limit |
| 5 | Global ceilings | §5.2 | `Limits` | Budget limit; time limit; retry refused (dispatch ceiling) |
| 6 | Bounded assessment | §5.3 | `assess`, evidence selection | Assessment split; packing failure; missing criterion |
| 7 | Three-part acceptance | §1, §9 | — | Live acceptance only |
| 8 | Production-path scenarios | §8 | Boundary fakes, patching guard | All of §8 |

**Not yet addressed:** the evidence-selection caps (how many supporting items per criterion) and the report reserve size are configuration values to be set in phase 3 from the M3 corpus. Deterministic rules R02, B02 and B03 get unit tests in phase 3, not scenarios.

---

## 12. Phase 0 record (complete, 4 December 2026)

- Branch `controller-replacement`; baseline tag `pre-replacement`.
- `legacy/` removed from the branch (kept at the tag); the M2 audit helper moved to `tests/m2_reference_binding.py`.
- Disposable `research_test` database: `make test-db` creates and migrates it and positively identifies it (name ends in `_test`, both URLs name it, database marker set only by `make test-db`). The test fixture fails on any unmarked database.
- Contract modules in `src/research_engine/pipeline/`; `loop.run` raises `NotImplementedError`.
- The production `research` database was not touched.

## 13. Phase 1 record (complete, 4 December 2026)

- `ledger.py`, `caller.py` and `repository.py` added (about 700 lines). The existing schema is used unchanged: `runs` holds the run (fingerprint in `config_hash`, mode, round in `wave`, stored outcome in `settings`), `agent_executions` holds one row per physical dispatch, and `usage` holds one settlement row per dispatch.
- Decisions made while implementing:
  - The model port now takes `instructions` (the role prompt). The pipeline owns prompts, so the prompt is part of the call identity and the admission bound.
  - A failed call with a 4xx status is settled at zero, because the provider refused it before processing. Any other failure is charged at its bound.
  - A non-retryable provider error is not retried and raises `ProviderUnavailable`.
  - Only one run per project may be active, which the existing schema enforces. A new run therefore superseded an unfinished one: it was settled, cancelled with stop reason `superseded`, audited, and could no longer be resumed. Its knowledge stayed in the project. *(Replaced on 13 December 2026: a new run is now refused while one is unfinished; see `deterministic-execution-audit.md` §16.)*
  - Active time is written with every settlement, so a crash loses at most the time since the last call.
- Unit tests: `test_ledger.py` (8, no database), `test_caller.py` (16) and `test_repository.py` (5). `make check`: 334 passed, 9 skipped, 35 xfailed (the scenarios, until phase 3).
- The production `research` database was not touched.

## 14. Phase 2 record (complete, 4 December 2026)

- Stages added (about 1,050 lines): `policy.py`, `discovery.py` (search and candidate selection), `retain.py` (fetch and retention), `extract.py`, `verify.py`. Shared pieces: `corpus.py` (the work queue on the existing tables), `packing.py` and `stage.py`.
- Kept code reused: `canonical_url` and URL safety, text extraction (`document_text`), text normalisation, and the extraction and verification schemas. Passage splitting and content-addressed storage were copied into `corpus.py` so the pipeline does not depend on the old services.
- Decisions made while implementing:
  - `SourcePolicy` now carries the reviewed rules as `SourceRule` entries: path prefixes, exclusions, passage-only retention with a character allowance, and restriction markers. `policy_from_config` maps trusted retention permissions from `acquisition.yaml`; pending and no-retention rules are left out.
  - The queue lives in the existing tables. A passage is pending until its `extracted_for` holds every criterion key of the brief. A link is pending while `unverified`. Denials are `source_denied` audit events.
  - Each criterion is a `tasks` row keyed by a hash of its text, because claims need a task. Claims therefore carry over between runs and briefs of the project.
  - A query is sent once per project; its identity is stored with the search dispatch. A failed search does not count, so it can be tried again later.
  - Candidates are taken round-robin across queries, up to `documents_per_round`.
  - The redirect chain is checked hop by hop after the fetch. Phase 3 must give the real fetch adapter (`SafeRetriever`) the policy as its per-hop `url_guard`, so a denied hop is never requested.
  - Work that cannot be done is closed, not left pending: an oversized passage or an unusable extraction is marked skipped; an oversized link or an unusable verification is marked `unverifiable`. A link the verifier simply did not answer stays pending for the next round.
  - Search failures are retried as separate admitted dispatches, then raise `ProviderUnavailable`. A failed fetch is recorded and skipped.
- Tests: `test_policy.py` (5, no database) and `test_stages.py` (13). `make check`: 352 passed, 9 skipped, 35 xfailed (the scenarios, until phase 3).
- The production `research` database was not touched.

## 15. Phase 3 record (complete, 4 December 2026)

- Added `plan.py`, `assess.py`, `write.py`, `knowledge.py` (assessments, admissible evidence, integrity, run counts) and the loop in `loop.py`; real adapters in `adapters.py` (OpenAI/OpenRouter, Tavily, `SafeFetch`); `brief_file.py` and the `research-engine pipeline run BRIEF --allow-paid` command, with an example in `config/pipeline-brief.example.yaml`. Role prompts live in `pipeline/prompts/`.
- All 35 scenario cases pass without the expected-failure marker, plus a new known-URL scenario.
- Decisions made while implementing:
  - **A round assesses only when the verified evidence changed** since the latest assessment (compared by signature). This replaces the "learned" flag, and it is what lets a resumed run finish an interrupted assessment.
  - **Assessments are project-wide.** Each is saved as a `round_assessed` audit event keyed by criterion text, so synthesis-only and later runs use the latest one. When the evidence has changed since, the criteria are reported stale.
  - **How research ended is saved before the writer runs.** A resume after a writer crash goes straight to the report.
  - **Integrity is re-checked before every report.** Retained originals and passages are re-hashed. A changed document is quarantined and dropped from the report, and the run stops with `integrity_failure` and a review reason.
  - **"Answered" in code needs cited supporting evidence.** Otherwise it is downgraded to partial, so opposing-only evidence never answers a criterion.
  - **A writer group that cannot be written falls back to cited rendering for that group.** The report is then `fallback`.
  - **Call reuse applies to the writer too.** A synthesis-only rerun on an unchanged corpus reuses the stored narrative and makes no call. The scenario now asserts that no other role runs, instead of requiring a writer call.
  - **`SafeFetch` checks the policy before each hop is requested.** A refused redirect is never fetched.
  - **The brief's known URLs are fetched in the first round without searching.**
  - **Model profiles come from the brief or from `config/agents.yaml`.** Defaults: planner→researcher, assessor→analyst, writer→synthesis.
- Kept code changed: `SourceTooLarge(ValueError)` replaces the bare `ValueError` for the download limit in `services/retrieval.py`. Old behaviour is unchanged.
- `make check`: 396 passed, 9 skipped, no expected failures. The pipeline is about 3,600 lines.
- No paid calls were made. The production `research` database was not touched.

## 16. Phase 4 record (complete, 4 December 2026)

- **Corpus:** the M3 acceptance project (`9e0f52f8…`): 135 passages, 141 claims, and 111 verified links from 76 distinct claims, across six criteria. It was copied with `pg_dump` into a disposable database, `research_m3replay_test`, which carries the test marker. Production was only read.
- **Tool:** `scripts/replay_m3.py` refuses unmarked databases. It maps the old `req-N` requirement ids to the brief's criteria and marks the old engine's passages as extracted. It then runs synthesis-only and prints the spend reconciliation and a repetition check.
- **Real-writer result** (`gpt-6.1-terra`, `terra_medium`):

  | Measure | Value |
  |---|---|
  | Calls | One, no correction |
  | Tokens | 9,103 input, 3,204 output |
  | Cost | $0.025123, matching the profile prices exactly |
  | Statements | 27 written, 0 rejected |
  | Repetition | none exact, none near |
  | Reconciliation | ledger equals usage rows; every dispatch settled |
  | Rerun | reused the stored narrative: 0 dispatches, $0 |

- **Reporting quality:**
  - Statements are cited and keep production, area and yield distinct, as well as observed and derived indicators.
  - Inferences are labelled, and unread datasets are called access leads.
  - Gate met: spend reconciled, no repeated statements.
- **Changes made in this phase:**
  - The writer now sends each distinct claim and stance once, with all of its links behind one label. Before, it sent 111 link entries for 76 claims, which invited repetition.
  - Provider errors keep a short, truncated provider message, so a refusal can be diagnosed.
  - A criterion never assessed against the corpus now reads "not assessed; see the findings above" instead of "unanswered (stale)".
  - `pipeline run` takes `--profile`, so role models can come from an execution profile.
- **Findings for the live runs:**
  - **The base model assignment points the writer at Gemini (`carbon_high`).** It has never succeeded here: production has no Gemini calls, and the replay got HTTP 400 `INVALID_ARGUMENT` from Google twice (no cost). The old engine wrote M3 with `terra_medium`. Live runs should use `--profile m3-hungary-crop-yields-and-drought` or name models in the brief until the Gemini schema problem is fixed or `config/agents.yaml` changes.
  - **Never run the fake writer on a database later used for a paid run.** Same profile and same request means the same call identity, so the paid run would reuse the fake text. The replay database was rebuilt before the paid run for this reason.
  - **Legacy data limits:** some old source titles lost their accents in the old engine, and old searches are stored under `acquisition_search`, so the replay report lists no searches. Fresh runs are not affected.
- **Total paid spend:** $0.025123. The production `research` database was not modified.

## 17. Phase 5 record (in progress, 4 December 2026)

- **Setup:**
  - The live runs use a disposable database, `research_live_test`, with a new empty project for each attempt. Production is unchanged.
  - The briefs are `config/acceptance/{m3,financing}.yaml`. Each takes its question and six criteria from the original project.
  - Models: `luna_low` for planner, extractor and assessor; `terra_medium` for verifier and writer.
  - The reviewer's checklists are in `docs/acceptance/phase5-rubrics.md` and are never an engine input.
- **M3 attempts** (total $1.355 of the $2 allowance):

  | # | Spend | Stop | What happened | Change made afterwards |
  |---|---|---|---|---|
  | 1 | $0.128 | no useful action | Every result was refused: briefs had no way to load the project's reviewed permissions, and the base config permits nothing | Brief field `sources.permissions_file`, reading a reviewed project file's trusted rules |
  | 2 | $0.271 | provider unavailable | The assessor proposed a search with language "hungary"; the provider rejected it, and one rejected search stopped the run | Query languages must be brief codes; a rejected search is skipped; only 401/402/403 stop |
  | 3 | $0.146 | no useful action | Each extraction batch (about 60,000 characters) hit the extractor's 4,096-token reply limit, so every reply was cut off; with no evidence, nothing proposed new searches | Extraction batches bounded by reply size (4 characters per output token) |
  | 4 | $0.810 | max rounds (correct) | Clean: 24 searches, 24 documents, 173 verified links, 85 dispatches all settled and reconciled. All six criteria partial | — (see below) |

- **Attempt 4 against the checklist:**
  - **Operational:** pass. Correct stop reason, spend reconciled, report delivered, both languages searched.
  - **Reporting:** partial. Statements are cited, qualified and not repeated. But the criteria answers leak internal evidence labels ("E21/E31"), and one answer gives the drought overlap differently from the findings.
  - **Substantive:** fail. Found KSH 4.1.21, 4.1.15, 6.4.1.8 and county maize results, and handled the units, the 2018 territorial change and the PAI construction well. Missed HungaroMet (odp.met.hu was never reached) and the Copernicus drought indicators, and found no historical wheat county series or mez0018/0071/0072 (2023 county-level wheat and maize yields were acquired). Discovery was skewed: 21 Hungarian searches to 3 English ones, none aimed at the EU publishers.
- **Process correction (the reviewer's direction):**
  - Fixing and restarting between attempts repeated the old pattern. From here on: one live attempt at a time, no code change while it runs, fixes made offline with tests, and approval before the next paid run.
  - After attempt 4, the stopping rule was made action-driven (§5.3). The "zero results" scenario now expects one assessment and a stop only when no new search remains. A new scenario covers adapting discovery before any evidence exists.
- **Financing run** (run `1d29522a`, one unattended run, $0.734984 of $2):
  - Stopped at max rounds after 24 searches (15 Hungarian, 9 English), 18 documents and 132 verified links. All 80 dispatches settled and reconciled.
  - **Operational:** met. **Reporting:** partial. **Substantive:** not met.
  - The engine found the MFB 2025 working-capital programmes, Agrár Széchenyi Kártya measures and guarantee schemes through Magyar Közlöny and Commission sources. It found no commercial product: the provider sites (MFB, KAVOSZ, AVHGA, the banks) are outside the reviewed permissions.
  - Item-by-item scores are in `docs/acceptance/phase5-rubrics.md`.
- **Defects found in the finished runs** (fixed offline after the reviewer's approval; no paid calls):
  1. **`www.` rule mismatch:** the policy strips `www.` from the URL host but not from rule domains, so the reviewed `www.mnb.hu` rule never matches. This made at least one MNB press release, under a permitted path, wrongly refused.
  2. **One refusal reason for everything:** a path outside a reviewed rule and an unreviewed host both read "outside the source policy", so the report cannot state its permission limits accurately.
  3. **Internal labels leak:** the assessor's criterion answers repeat internal evidence labels ("E21/E31") or talk about "labels". Those answers go into the report verbatim.
  4. **Criteria and findings disagree:** the criteria answers come from the assessor and the findings from the writer, so they can disagree (M3's overlap years; financing's Eximbank and 20-year-term details).
  5. **Stop reason not actionable:** when most candidates are refused by policy, the report does not say that policy, not rounds, was the binding limit.
- **Fixes (offline):**
  1. A `www.` rule now matches its own site with or without `www.`, and no other subdomain.
  2. Refusals now give one of two reasons: "is not a reviewed publisher" or "is reviewed, but this path is not among its permitted paths".
  3. and 4. The report's Criteria section shows each criterion's status and its gaps; the narrative is the writer's findings alone. Gaps that cite request labels are dropped, and the assessor prompt forbids them.
  5. When refused results outnumber retained documents, the report says that source permissions limited the research, with counts for each refusal reason.
- **Offline check:** re-deciding the financing run's 111 recorded refusals under the fixed policy changes exactly one: the MNB press release on the agricultural moratorium, under a permitted path. The other 110 are 80 unreviewed publishers and 30 paths outside reviewed rules.
- **Review outcome (4 December 2026):**
  - The replacement controller is accepted operationally.
  - Substantive and reporting acceptance remain open for both runs and are not recorded as passed.
  - Controller acceptance is now separate from research-quality work. The three effectiveness problems the reviewer found are analysed in `docs/research-quality-proposals.md`. Phase 6 scope is in `docs/phase6-removal-inventory.md`.


## 18. Research-quality improvements (offline, 4 December 2026)

Approved after the Phase 5 review and implemented without paid calls. No new agent, stage, model call or output schema. Kept separate from the Phase 6 migration.

1. **Search selection** (`discovery.unattempted`, `order_queries`, `_select`):
   - Proposed searches are taken round-robin across criteria: unanswered criteria first, then partial, then answered, so later criteria are no longer starved.
   - Within a pass, the language used least so far is preferred. This is a preference, not a quota.
   - A `site:` search aimed at an unreviewed or denied host is dropped before dispatch.
   - Among candidates of equal rank, a permitted publisher with no retained documents comes first.
   - The assessor is told to target permitted publishers that have yielded nothing yet.
2. **Extractor context** (`extract`, `extractor.txt`):
   - The request now carries the question, the jurisdiction and the reference date (the run's start date).
   - The instruction separates material evidence from information on other subjects, including in multi-topic gazettes. Historical material stays material when its period is stated. `time_period` and `units` are always filled when the passage gives them.
   - Relevance is not filtered in code: a jurisdiction filter would not catch the Phase 5 cases (the claims about Chad carry "Hungary, Republic of Chad").
3. **Writer and report** (`write`, `writer.txt`, `assess`):
   - The writer and the assessor receive each claim's `time_period` and `units` and the reference date.
   - The report keeps the writer's section headings and prints each statement's qualifications under it.
   - Bindings are unchanged: a statement citing an unknown label is dropped. No claim is published merely because it carries a date or a quantity; the proposed "further verified details" section was not built.
- **Offline re-render** (`scripts/rerender_phase5.py`): both Phase 5 reports were re-rendered from the stored writer output. Before rendering, the script rebuilds the original writer request and checks that its call identity equals the stored one, so every label is proven to bind to the same evidence. Both matched. The originals are unchanged; the re-renders are `docs/acceptance/reports/*-rerendered.md`.
  - Financing: 4 sections, 14 statements, 19 qualifications, 0 rejected. The dairy-processing contract window to 31 December 2026 and the historical status of the 2001 and 2020 schemes now appear.
  - M3: 4 sections, 23 statements, 23 qualifications, 0 rejected.
- Whether the extractor and search changes improve research quality can only be judged in a live run, which needs separate approval.

## 19. Phase 6 record (complete, 4 December 2026)

Completed before factual research acceptance, by the reviewer's decision. No paid call; production database unchanged. Detail in `docs/phase6-removal-inventory.md`.

- **Exports** (`555600d`): `run export-research` copies saved reports; nothing is regenerated.
- **Strategic tasks** (`5fd1231`): `Engine._task` runs each task attempt as a pipeline investigation inside the strategic run (`pipeline.Scope`, `workflow/investigation.py`):
  - no second run row, because a project may have only one active run;
  - claims belong to the strategic task;
  - the investigation's state is kept on the task;
  - spend is booked once on the strategic budgets;
  - the graph receives the coverage shape it already read.
- **Removal:** the factual controller (`EvidenceAcquisition`, evidence and answer services, search, stage budgets, source authority, acquisition store), synthesis-only and continuation, and their tests.
  - `Engine.operation` keeps exactly the checks strategic dispatch reaches.
  - Kept against the inventory: `operation_exposure` (dispatch wrapper and accounting), `run_diagnostics`, `plan repair`, and the stage-policy schema for decoding historical settings.
- **Verification:**
  - `make check`: 242 passed, 1 skipped.
  - Strategic regression tests drive a real strategic run with fake boundaries.
  - Historical exports are byte-identical before and after removal.
  - The Phase 5 re-render is unchanged.
- **Remaining limitations** (accepted, not to be addressed now; detail in the inventory):
  - strategic investigations run sequentially;
  - imported project documents are not task background;
  - there is no separate critique stage;
  - live strategic execution is unvalidated.
- **Closed:** the controller replacement and clean-up are complete. No further architectural change or code-size reduction. Work returns to factual research acceptance (§17, §18).
