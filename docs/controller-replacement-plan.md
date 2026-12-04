# Controller replacement plan

**Status:** Draft for decision | **Date:** 4 December 2026 | **Baseline:** `dd573eb`
**Scope:** Factual research mode (spec F01, F03–F08, F10). Strategic planning (F02 broad mode, F09 strategic) is deferred and untouched.

This plan replaces the parts of the engine where failures start: the research loop, the shared operation wrapper and coverage assessment. It keeps the parts that have worked in live runs. It is a plan only. No code has been changed.

---

## 1. Why replace instead of patch

Evidence from the review of `dd573eb`:

| Problem | Where | Consequence |
|---|---|---|
| Almost every exception subclasses `ValueError` (budget, provenance, provider, context, URL safety, validation), plus 333 bare `raise ValueError` | `services/budgets.py`, `providers/diagnostics.py`, `providers/openai.py`, `services/document_text.py`, `services/retrieval.py` | A handler for one error catches the others: E14, R01, M09. `engine.py:1166` still turns *any* `ValueError` raised in a validator into a paid correction call |
| One 896-line method does caching, recovery, reference packing, budget admission, deadline and writer/coverage reserves, and role-specific correction trimming | `Engine.operation`, `workflow/engine.py:602` | A fix for one stage changes the path used by every other stage |
| A ~770-line loop driven by a 16-key untyped `state` dict and ~20 stop-reason strings that overwrite each other | `EvidenceAcquisition.run`, `services/acquisition.py:1385` | Paths nobody has traced. R09 is one of them |
| Budget guards are raised inside provider adapters through a callback | `persist_dispatch`, `engine.py:961` | Every adapter has to know every guard type |
| Every outcome ends in `review / human_review_required` | `_research_result`, `_task` | Success, partial and crash look the same from outside |
| Tests replace the functions whose interaction fails (84 monkeypatches; `assess_questions`, `extract` and `verify` each replaced in 7+ tests) | `tests/` | Green suite, failing live runs |

**R09, diagnosed.** The financing run made 6 coverage calls, 0 searches and 0 fetches. The initial assessment was capped at one request (`max_requests=1`), so it assessed only `req-1`. That call returned no follow-up queries. The loop only searches on model-proposed queries, so it exited with `no_new_question_directed_work`. The closing reassessment of `req-2` to `req-6` then produced 4 valid hu/en queries, but the loop had already ended and nothing used them.

Each past fix was locally correct. The structure is what keeps producing new failures.

---

## 2. Design principles (hard rules, checked in review and CI)

1. **One loop, typed state.** The controller holds a frozen dataclass state, not `dict[str, Any]`. Stop reasons are one `Enum`.
2. **Searching never depends on the model volunteering queries.** Required languages and unresolved criteria always produce queries deterministically.
3. **The call wrapper knows nothing about roles.** No `if role == ...` in it.
4. **Typed error hierarchy outside `ValueError`.** `except Exception` appears only at the single top-level run boundary. `except ValueError` is banned in the pipeline package.
5. **Validators return results, they don't raise for bad items.** `validate(output) -> (accepted, rejected)`. Raising is reserved for integrity violations.
6. **Admission happens before dispatch, outside adapters.** Adapters make one physical call and return or raise `ProviderError`.
7. **A report is always attempted once research stops**, unless an integrity violation affects the corpus.
8. **Human review only with an explicit reason** (an integrity violation or a configured approval gate), never by default.
9. **Size limits.** No function over 80 lines; the new package stays at or under 3,500 lines.
10. **Tests fake only the external boundary** (model, search, HTTP fetch). Monkeypatching anything in the pipeline package fails CI.

---

## 3. Target architecture

New package `src/research_engine/pipeline/`. The existing package stays in place until live acceptance (phase 5).

```text
pipeline/
  errors.py      typed hierarchy (~60 lines)
  outcome.py     RunOutcome, StopReason (~80)
  ledger.py      USD + active-time admission, report reserve, dispatch receipts (~250)
  caller.py      generic model call: admit → dispatch → receipt → parse → validate → ≤1 correction (~250)
  policy.py      source permission checks, moved from EvidenceAcquisition.source_policy/_domain_can_process (~250)
  repository.py  typed reads/writes on the existing tables (~400)
  stages/
    plan.py      criteria → queries, with deterministic guarantee (~200)
    search.py    run queries, record receipts, balanced result selection (~200)
    fetch.py     SafeRetriever + policy + save_document (~200)
    extract.py   passage groups → claims, request-local refs (~350)
    verify.py    grouped link verdicts (~250)
    assess.py    ONE call per round for all criteria (~300)
    write.py     narrative by criterion/subject, statement validation, fallback (~450)
  loop.py        the controller (~200)
```

### 3.1 Error hierarchy

```python
class EngineError(Exception): ...
class ResourceLimit(EngineError): ...            # stop research, still write the report
class BudgetLimit(ResourceLimit): ...
class TimeLimit(ResourceLimit): ...
class ProviderUnavailable(EngineError): ...      # transport retries done; stage degrades
class ModelOutputInvalid(EngineError): ...       # whole response unusable after correction
class IntegrityViolation(EngineError): ...       # provenance/hash/permission breach: fail closed for affected material
class ConfigError(EngineError): ...              # before any dispatch
```

Source-level permission denials and unsafe URLs are **recorded outcomes** (`FetchResult.denied`), not exceptions.

### 3.2 The loop

```python
async def run(brief: Brief, deps: Deps) -> RunOutcome:
    corpus = await deps.repo.load_admissible(brief)        # reuse earlier knowledge
    queries = await plan(brief, corpus, deps)              # always ≥1 per required language × unresolved criterion group
    assessment = Assessment.empty(brief)
    stop = StopReason.MAX_ROUNDS
    try:
        for round_no in range(1, brief.limits.max_rounds + 1):
            queries = dedupe(queries, corpus.attempted_queries)
            if not queries:
                stop = StopReason.NO_USEFUL_ACTION
                break
            results = await search(queries, deps)
            docs = await fetch(select_balanced(results, brief), deps)
            claims = await extract(corpus.unprocessed(docs), brief, deps)
            await verify(claims, deps)
            corpus = await deps.repo.load_admissible(brief)
            assessment = await assess(brief, corpus, deps)  # one call, all criteria
            await deps.repo.save_round(round_no, queries, assessment)
            if assessment.all_answered:
                stop = StopReason.ANSWERED
                break
            queries = assessment.next_queries + required_language_gaps(brief, corpus)
    except ResourceLimit as limit:
        stop = StopReason.RESOURCE_LIMIT
    except ProviderUnavailable:
        stop = StopReason.PROVIDER_UNAVAILABLE
    report = await write(brief, corpus, assessment, deps)    # uses the protected report reserve
    return await deps.repo.finish(brief, stop, assessment, report)
```

`IntegrityViolation` is not caught here. It propagates to the run boundary, which records it, isolates the affected material and opens a review with that reason.

A retained-only continuation and a synthesis-only run are **the same function** with `max_rounds=0`. No separate recovery path.

### 3.3 Caller (replaces `Engine.operation`)

```text
call(role, request, schema, validate):
  key = hash(role, model, request)
  if completed receipt for key: return stored result        # idempotent resume
  ledger.admit(packed request, profile)                      # raises BudgetLimit/TimeLimit before dispatch
  for transport attempt in 1..profile.retries+1:
      receipt = append dispatch row (started)
      raw = adapter.call(...)  # one physical call; ProviderError on failure
      receipt.settle(usage)    # unknown usage → conservative exposure, never zero
      break on success; retry only 408/429/5xx/timeout
  parsed = schema.parse(raw)   # parse failure → one correction call with the error message
  accepted, rejected = validate(parsed)
  if nothing accepted and rejected: one correction call listing only the rejected items
  store result + rejected items; return CallResult(accepted, rejected, receipts)
```

Reference packing (request-local `E1`/`P1` labels) is done by each **stage** before calling. The caller doesn't know about it. Request-local labels apply to every stage, including the writer and verifier.

### 3.4 Ledger (replaces stage budgets + exposure/contingency machinery)

- Two hard limits per run: **USD** and **active seconds**, plus `max_rounds`.
- A fixed **report reserve**, taken from both limits at start (default 25% of USD and the writer timeout × expected writer calls). Research admission can't spend it.
- One append-only `dispatches` history (keep the existing `AgentExecution` + `UsageRecord` tables): started, settled, unknown.
- Optional per-stage caps are dropped from the default profile. Per-stage spending is *reported*, not gated.

### 3.5 Assessment (replaces the coverage subsystem)

- One model call per round covering all criteria. The input is compact verified evidence grouped by criterion, with request-local refs.
- Output per criterion: `answered | partial | unanswered`, answer text, evidence refs, material gaps, up to 3 next queries.
- Deterministic checks after the call: refs exist, `disconfirmation_examined` is forced false when no original text was supplied, and combined completion is derived from the components.
- No initial/progress/final phases, no reuse signatures, no correction reserves. With 4 rounds this is ≤4 calls, against 48 in both M3 runs.

### 3.6 Writer

- Input: the whole admissible corpus, grouped **by criterion, then subject**, not by acquisition batch. If it's too large, split by criterion. Each group sees the claims already stated in earlier groups, so it doesn't repeat them.
- Keep the existing `validate_statement` / `bind_narrative` rules: invalid statements are dropped individually and recorded.
- Admission sizes the output allowance to fit the report reserve automatically (no per-run token proposal).
- Fallback: a deterministic cited rendering of verified claims per criterion, labelled as fallback.
- Zero evidence: an honest "no admissible evidence" report listing queries tried, denials and next prerequisites.

### 3.7 Outcome

```python
@dataclass(frozen=True)
class RunOutcome:
    stop: StopReason                  # ANSWERED | NO_USEFUL_ACTION | MAX_ROUNDS | RESOURCE_LIMIT | PROVIDER_UNAVAILABLE | INTEGRITY_FAILURE
    criteria: dict[str, CriterionState]
    report: ReportKind                # NARRATIVE | PARTIAL_NARRATIVE | FALLBACK | NO_EVIDENCE | NONE
    searches: int; fetches: int; documents: int; verified_links: int
    spend_usd: Decimal; unknown_exposure: Decimal
    review_reason: str | None         # only for integrity/approval gates
```

The CLI prints it as one block: what stopped, why, what was found, what it cost, where the report is.

---

## 4. Keep / adapt / drop

| Component | Decision | Notes |
|---|---|---|
| `services/retrieval.py` (`SafeRetriever`, `canonical_url`) | Keep | URL/DNS/redirect safety; change `UnsafeURL` to a recorded outcome |
| `services/acquisition_store.py` (`document_text`, `segments`, `save_document`) | Keep | |
| Redirect-chain receipt validation (R04 fix) | Keep | Move into `policy.py` |
| `services/search.py` `TavilySearchClient` | Adapt | Remove the broad `except (…ValueError…)`; raise `ProviderUnavailable` |
| `providers/openai.py` `StructuredProvider`, `providers/usage.py` | Keep | One physical attempt; error type → `ProviderUnavailable` |
| `agents/evidence.py`, `agents/answers.py` schemas, `pack_references`, `resolve_references` | Keep | Apply to all stages |
| Extraction/verification rules in `services/evidence.py` | Adapt | Logic kept; glue rewritten. It currently reaches into the controller through `c: Any` (116 `c.*` uses) |
| `validate_statement`, `bind_narrative` (`services/answers.py`) | Keep | Wrap as a validator returning accepted/rejected |
| DB schema (`db/models.py`), migrations | Keep | No schema change needed for phase 1–4 |
| Project config, source rules, fixtures | Keep | |
| `Engine.operation`, `_operation_preflight`, observer callback | Drop | Replaced by `caller.py` + `ledger.py` |
| `EvidenceAcquisition.run` / `restore`, `assess_questions` phases | Drop | Replaced by `loop.py`, `assess.py` |
| `create_continuation`, `synthesize_only` | Drop | `max_rounds=0` run |
| Stage budgets, exposure bounds, contingency, reconciliation layers | Drop from default path | Keep the read side for exporting old runs |
| LangGraph for factual runs | Drop | Resume = per-round checkpoint row + idempotent call receipts. Keep LangGraph only if strategic mode is revived |
| `strategy.py`, documentation services, `_strategic_*` | Freeze | Not imported by the new path |
| `legacy/` | Remove from `main` | Kept under a tag |
| Incident/benchmark execution profiles | Remove from `config/` | Kept as test fixtures where used |

---

## 5. How each recorded defect is handled

| Defect | Handling in the new design |
|---|---|
| E14, R01, M09 (wrong exception caught) | Structural: typed hierarchy, no `ValueError` catching (§3.1) |
| R09 (no search on cold start; closing queries discarded) | Structural: deterministic query guarantee (§3.2); no separate closing assessment |
| M04, M10, coverage at 48 calls | Structural: one assessment call per round (§3.5) |
| M11, E15 (receipt loss, double counting) | Structural: append-only dispatch rows, idempotent keys (§3.3–3.4) |
| R03, R05 (reserves consumed, writer over stage cap) | Structural: report reserve taken at start; writer sized to it (§3.4, §3.6) |
| R08, M13 (report blocked by lifecycle/flags) | Structural: report always attempted; no lifecycle prerequisite (§3.2) |
| M12, M07 (ID transcription) | Kept fix, extended to all stages |
| E03, E04, R06 (exact quotes, sibling salvage) | Kept: passage-ID selection, accepted/rejected validators |
| R04 (redirect identity) | Kept fix |
| B02, B03 (verification semantics, combined criterion) | Kept: deterministic combined completion in `assess.py` |
| M03, E13 (source balance, usable-source counting) | Kept rule in `select_balanced`; scenario test |
| M08, R07 (repetitive cross-batch report) | Writer groups by criterion and passes forward already-stated claims; scenario test checks there are no duplicate statements |
| R02 (false original-examination claims) | Kept deterministic override |
| Permission scope (financing) | Not a code defect. The no-evidence/partial report states denials explicitly |

---

## 6. Test strategy

**Fakes only at the boundary.** `FakeModel` answers by role from a scripted list, `FakeSearch` returns fixture results, `FakeFetcher` serves local HTML/PDF fixtures. Tests run against a disposable Postgres (`ARE_TEST_DATABASE_URL`). A CI check fails on `monkeypatch.setattr` targeting `research_engine.pipeline`.

**Scenario suite** (each one runs `loop.run` end to end and asserts the full `RunOutcome` plus report existence):

1. Cold start, no evidence, model proposes no queries → searches still run in every required language (R09).
2. Happy path, 2 criteria, answered in round 1 → narrative report.
3. All search results denied by policy → `NO_USEFUL_ACTION` + no-evidence report listing the denials.
4. Budget hits the limit during extraction → `RESOURCE_LIMIT`, report written from the reserve.
5. Writer returns invalid JSON twice → fallback report.
6. Writer returns 10 statements, 2 invalid → 8 kept, 2 recorded.
7. Provider 429 then success → one retry, two dispatch rows, correct spend.
8. Process killed after each stage, then resumed → no repeated completed dispatch, same final outcome.
9. Search returns zero results every round → `NO_USEFUL_ACTION` after deduplication, honest report.
10. Retained-only run (`max_rounds=0`) over an existing corpus → report, zero search/extract/verify calls.
11. Integrity violation (passage hash mismatch) → affected material excluded, review opened with that reason.
12. Opposing-only claim → never used as affirmative support (M09).

**Replay fixtures.** Build offline cases from saved artifacts: the financing run (with the recorded empty-query `req-1` response) and the remediated M3 corpus for writer-only runs.

---

## 7. Phases and gates

| Phase | Work | Gate to proceed |
|---|---|---|
| 0. Prep | Tag `pre-replacement`; remove `legacy/` from `main`; switch to small commits; write the scenario tests (failing) and the fakes | Scenarios written and reviewed against the spec |
| 1. Foundations | `errors.py`, `outcome.py`, `ledger.py`, `caller.py`, `repository.py` | Unit tests for admission, idempotent resume, retry, correction, receipts |
| 2. Stages | `policy`, `search`, `fetch`, `extract`, `verify` adapted from kept code | Stage tests with boundary fakes; no `c: Any` |
| 3. Loop + assessment + writer | `plan`, `assess`, `write`, `loop`; new CLI command `research-engine research run` beside the old one | All 12 scenarios pass; financing replay searches hu+en |
| 4. Offline acceptance | Replay M3 corpus through the writer; check accounting reconciles | Writer report has no duplicate statements; spend matches receipts |
| 5. Live acceptance | Financing question and a fresh M3, **unattended**, $2 cap each | Criteria in §8 met on both |
| 6. Removal | Delete old controller, operation wrapper, coverage subsystem and their tests | Suite green; production code under ~12k lines |

Phases 1 and 2 can run in parallel once `errors.py` and the `caller` interface are fixed.

---

## 8. Live acceptance criteria

Both live runs must meet all of these without manual repair:

- Search runs in every required language, starting from a cold start.
- Coverage/assessment uses ≤ `max_rounds` calls.
- A report is saved: a narrative where evidence exists, otherwise the honest no-evidence report.
- `RunOutcome` states the stop reason, findings counts, spend and report location in the CLI output.
- No review is opened unless an integrity or approval gate fired.
- All dispatches are reconciled once, with no unexplained exposure.
- Research quality judged first: report claims trace to retained passages, and genuine gaps are stated.

---

## 9. Risks

| Risk | Mitigation |
|---|---|
| Losing edge-case handling learned in the old code | §5 maps every defect to a structural fix or a scenario test; the old code stays in place until phase 5 |
| A rewrite turns into another expanding infrastructure project | Line budget (≤3,500 new), function size rule, frozen scope (factual only), phase gates |
| Model quality limits remain (weak queries, verbose writer) | Not solved by architecture; measured in live acceptance and tuned through prompts and config |
| Financing permissions keep evidence thin | Expected; the report must say so. Widening permissions is a policy decision, not code |

---

## 10. Decisions (approved 4 December 2026)

1. **LangGraph is dropped from the factual path.** Resume uses per-round checkpoint rows and idempotent call receipts.
2. **Default limits are USD + active time + rounds only.** Stage caps are removed; per-stage spend is reported.
3. **Strategic mode stays frozen** until factual live acceptance passes.

## 11. Phase 0 (complete, 4 December 2026)

- Branch `controller-replacement`; baseline tagged `pre-replacement` (`dd573eb`).
- `legacy/` removed from the branch (available at the tag). Its one test dependency, the M2 audit helper, moved to `tests/fixtures/m2-synthesis-rejection/reference_binding.py`.
- Boundary fakes: `tests/pipeline/pipeline_fakes.py`. Scenario suite: `tests/pipeline/test_scenarios.py` (expected to fail until phase 3).
- CI guard against patching pipeline internals: `tests/pipeline/test_no_internal_patching.py`.
- Contract modules (no behaviour yet): `pipeline/errors.py`, `outcome.py`, `brief.py`, `boundary.py`, `schemas.py`; `loop.run` raises `NotImplementedError`.
- Disposable test database `research_test` in the existing container: `make test-db` creates and migrates it; `make check` now runs the full suite against it. Previously about half the suite was silently skipped without a database.
- Result: 302 passed, 9 skipped (paid test, offline M3 clone), 16 scenario tests xfailed with `NotImplementedError` as intended. The production `research` database was not touched (row counts and latest audit event compared before and after).
