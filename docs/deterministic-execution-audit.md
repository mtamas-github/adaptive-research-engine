# Deterministic research execution: Phase A responsibility audit

Phase A of the "deterministic execution with AI-assisted intelligence" initiative: map the current
execution lifecycle, classify every major responsibility by who decides it, and propose a
keep / change / remove inventory and an incremental plan. No application changes were made.
Written against `controller-replacement` at `890ef0e`. Domain-independent.

Sections 1–7 are the audit (facts from the code, measured). Sections 8–11 are the proposal and
are marked as such; they need review before Phase B.

## 1. Summary

- The application contains **two research controllers**: the factual pipeline
  (`pipeline/`, 10,394 lines, the one used for all live research since the replacement) and the
  retained strategic controller (LangGraph `workflow/engine.py` with its services, 8,662 lines
  not reachable from the pipeline, plus shared services the pipeline still pulls in indirectly).
- Inside the pipeline, **code already decides** admission, permissions, retrieval, deduplication,
  queues, child scheduling, accounting, recovery, integrity checks and report rendering.
- The decisions still taken by a model that the initiative assigns to code are concentrated in
  **one call, the assessor**: it proposes the next searches and their intent labels, selects links,
  rates further search value (which feeds the stop rule) and proposes child investigations. About
  half of its prompt (5.3k of 9.3k characters, including the programme addenda) concerns these
  operational choices rather than assessment.
- Two live defects follow from that split: gaps disappear when the assessor proposes nothing
  (the run ends as `no_useful_action`), and a proposal stops an execution before an authorised
  child runs.
- The strategic controller already has the persistent plan → task DAG → deterministic
  eligibility shape the initiative describes, but on a second, heavier stack (LangGraph state,
  budget reservations, waves, human-review gates, business-strategy records). Its useful ideas
  (task dependencies, priorities, recorded plans) can be applied in the pipeline using tables that
  already exist; the rest can be retired.

## 2. Current execution lifecycle (factual pipeline)

`loop.run` → `research` (round 0: `plan`; rounds: `_round`) → `_reassess` → `report` → `write` →
`save_files`, `programme.write_summary`.

| # | Step | Function | Decided by |
|---|---|---|---|
| 1 | Load and validate brief; fingerprint; frozen source policy | `brief_file.load_brief`, `policy.policy_digest` | code |
| 2 | Open or resume the run; recover an interrupted child | `Repository.open`, `programme.recover` | code |
| 3 | Programme: children, ownership, takeover, execution context | `programme.refresh`, `execution_context` | code |
| 4 | Initial queries (round 0 only), continuation-aware | `plan.plan`, `plan.continuation` | **planner** |
| 5 | Process retained passages: extract claims, offer reuse | `extract.extract` | extractor; code around it |
| 6 | Verify claims and evidence sets | `verify.verify` | verifier; code validates structure |
| 7 | Reintegrate child findings into the programme | `programme.reintegrate` | code; extractor decides relevance |
| 8 | Known URLs; pending selected links | `known_candidates`, `follow.pending` | code |
| 9 | Order and deduplicate queries; criterion starvation guard | `discovery.unattempted`, `order_queries` | code |
| 10 | Search, select hits, fetch, robots, permissions, retain | `discovery.search`, `retain`, `policy.decide` | code |
| 11 | Assess criteria | `assess.assess` | **assessor** |
| 12 | Next searches and their intents | assessor `next_queries`, `intent` | **assessor** |
| 13 | Links to follow (from code-built offers) | assessor `follow_links`, `follow.record_choices` | **assessor** |
| 14 | Further search value per criterion | assessor `further_search_value` | **assessor** (feeds 17) |
| 15 | Child proposals, continuations, reason for none | `ProgrammeAssessment`, `programme.check/consider` | **assessor**; code validates |
| 16 | Run eligible children, allocate, reintegrate | `programme.investigate/eligible/allocate/complete` | code |
| 17 | Stop: answered, sufficient, no work, proposals, limits | `_complete`, `_sufficient`, `_round`, `research` | code, from fields 11–15 |
| 18 | Final reassessment after child results | `_reassess` | code (+ assessor) |
| 19 | Report: parts, consolidation or summary consolidation | `write.write`, `consolidate` | **writer**; code selects, binds, renders |
| 20 | Dossier, executive summary, programme summary | `render_dossier`, `write_summary` | code |

## 3. Responsibility classification (initiative §16)

### 3.1 Already controlled deterministically (keep)

| Responsibility | Where |
|---|---|
| Resource admission (money, time, dispatches, searches, fetches), report reserve | `ledger.Ledger`, `caller.Caller` |
| Child allocations, reintegration margin, single-level sequential children | `programme.allocate`, `investigate` |
| Source permissions, frozen policy per run, default open-web rule | `policy` |
| Safe retrieval: address checks, redirects, DNS failures, robots.txt | `adapters`, `services.retrieval`, `services.robots` |
| Retention limits, passage-only sources, withheld content | `retain`, `corpus` |
| Query identity and deduplication; criterion starvation guard | `discovery.query_identity`, `unattempted`, `order_queries` |
| Source deduplication, unreadable and unreachable records | `retain`, `outcomes.unreachable` |
| Cooling of unproductive sites and approaches | `outcomes.cooling` |
| Link offers, queue order, retry of recoverable failures | `follow` |
| Incremental processing and knowledge reuse (per passage, per criterion) | `extract`, `corpus`, `programme.reintegrate` |
| Recovery, receipts, idempotent dispatch keys, interrupted-operation charges | `repository`, `caller` |
| Integrity re-hashing and quarantine | `knowledge.quarantine_broken` |
| Report selection, binding, rendering, degradation notes | `write` |

### 3.2 Controlled by a model where the initiative assigns control to code

| Responsibility | Current owner | Consequence observed |
|---|---|---|
| Whether further discovery happens (next searches) | assessor | none proposed → no work → `no_useful_action` |
| Identity of repeated research aims | assessor/planner labels | labels reinvented each round; cooling ineffective (follow-up run) |
| Whether a gap gets a bounded investigation | assessor (optional) | P4 and continuation: none proposed, gaps left without work |
| Whether research is worth continuing | assessor `further_search_value` | never `none` on broad criteria; runs end at the round limit |
| Programme execution order vs approval | code, but triggered by assessor output | authorised child pre-empted by a proposal |

Link selection (step 13) is semantic (which offered link is relevant) and stays a model task;
only its placement is in question (§9.2).

### 3.3 Responsibilities that are correctly model-owned (keep)

Query wording (planner), claim extraction and reuse relevance (extractor), semantic support
(verifier), criterion assessment (assessor, narrowed), synthesis (writer).

## 4. Duplicated responsibilities (strategic controller vs pipeline)

| Responsibility | Strategic controller | Factual pipeline |
|---|---|---|
| Execution loop and state | LangGraph graph `load → gate → schedule → execute → finish` with Postgres checkpoints (`workflow/engine.py`) | `loop.run/research/_round`, run state in `runs.settings` |
| Planning | Director `StrategicPlan` (objectives, decisions, tasks, dependencies), wave planning, plan repair, `investigation_plans` (`services/strategy`, `planning_context`) | planner queries; assessor proposals |
| Task model and eligibility | `TaskRepository.eligible`: dependencies, retries, recovery flags; `task_revisions`, `task_domains` (`services/tasks`) | `programme.eligible`: authorisations, once per execution; same `tasks` table and `transition` |
| Task execution | `workflow/investigation.py` runs a task as a scoped pipeline run (`Scope`) | `programme.investigate` runs a child as its own pipeline run |
| Budgets | reservations per task attempt (`budgets` table, `services/budgets`), accounting revisions and reconciliation (`services/accounting`, `reconciliation`) | `Ledger` admission over `usage` rows; child allocations |
| Missing-receipt exposure | `services/operation_exposure` | `ledger.model_bound`, `charge_interrupted` |
| Active time | `services/runtime` (run-wide, pauses for approval) | `Ledger.active_seconds`, saved per round |
| Completion | evidence-gated completion proposals, analyst and critic roles (`services/assessments`, `research_assessments`) | assessor + `_complete` / `_sufficient` |
| Human control | `human_reviews`, `review resolve`, graph interrupts (`services/reviews`) | `investigation approve/reject/defer/authorise/close/reopen/block` |
| Reports and exports | `services/reporting`, `research_exports`, documentation outbox | `write`, `render_dossier`, `write_summary` |
| Diagnostics | `services/run_diagnostics` | dossier |
| Model provider | `providers/openai.StructuredProvider` with budget reservations | `pipeline/adapters.OpenAIModel` |

Within the pipeline, three overlapping ways of relating executions exist: a **follow-up**
(`parent` run and parent brief file), **programme adoption** (`adopt`) and **programme children**.
A follow-up is semantically a child of a programme.

## 5. Coupling and reachability (measured)

Import analysis of `src/research_engine` (static, `ast`):

- **Not reachable from `pipeline/`: 8,662 lines in 26 modules**, chiefly `workflow/engine.py`
  (2,673), `cli.py` (1,307, mixed), `services/documentation` + `documentation_rendering` (1,083),
  `strategy` (520), `assessments` (379), `research_exports` (361), `workflow/investigation` (329),
  `reconciliation` (298), `reviews` (266), `run_diagnostics` (258), `importing` (197),
  `runtime` (194), `planning_context` (156), `providers/billing` + `catalogue` (336).
- **Reached from the pipeline only through thin links**:
  - `pipeline/adapters` imports `providers/openai` for `strict_schema` (one 15-line function);
    that module imports `services/budgets`, which imports `services/accounting` (957),
    `operation_exposure`, `providers/usage`, `diagnostics`.
  - `pipeline/investigations` and `programme` import `services/tasks.transition` (one function;
    the module also carries strategic eligibility, domains, revisions).
  - `pipeline/schemas`, `extract`, `verify`, `write` import `agents/evidence` and
    `agents/answers` (needed); `agents/answers` imports one class (`ResearchGap`) from the
    strategic `agents/schemas`, which imports `project_config`.
- **Strategic support inside the pipeline:** `repository.Scope`, the `INVESTIGATION` output key,
  `run(scope=...)` and their filters, about 50 lines, used only by `workflow/investigation`.
- **Tables** (by references in code): used by both — `tasks`, `runs`, `agent_executions`,
  `usage`, `audit_events`, `sources` and evidence tables. Strategic only — `objectives`,
  `questions`, `domains`, `task_dependencies`, `task_domains`, `task_revisions`, `decisions`,
  `decision_evidence`, `human_reviews`, `budgets`, `accounting_adjustments`,
  `investigation_plans`, `research_assessments`, `findings`, `assumptions`, `contradictions`,
  `risks`, `opportunities`, `artifacts`, `project_documents`, `document_revisions`,
  `documentation_events`. Pipeline only — acquisition documents, passages, links, link states.
- **CLI**: 55 commands; 10 belong to the pipeline (`pipeline run` and nine `investigation …`
  commands), the rest to the strategic controller, documentation, budgets, exports and setup.
- **Dependency**: `langgraph` and `langgraph-checkpoint-postgres` are used only by
  `workflow/engine.py` and the `cli` checkpoint setup.
- **Tests**: 12,309 lines; `tests/pipeline` 8,737 (of which `test_strategic_tasks.py` 296 tests
  the strategic bridge), top-level `tests/` 3,572, mostly strategic, accounting, documentation
  and exports.

## 6. Model roles: inputs, prompts and cost (measured)

Requests are built in code; the stored `agent_executions` keep outputs only. Token figures
are from `usage` over four recent live runs of one business project (two full-mode, one
retained-only programme execution and its continuation).

| Role | Request contents (code) | Calls | Avg input tokens | Cost | Prompt chars (operational share) |
|---|---|---|---|---|---|
| planner | question, criteria, languages, jurisdiction, continuation (states, established, gaps, pending work, discovery summary), parent findings | 2 | 4,858 | $0.0015 | 2,250 (~50%, appropriate: planning is its job) |
| extractor | question, criteria, passages with document context, reference date, reuse offers | 170 | 4,494 | $0.149 | 3,696 (~9%) |
| verifier | claim, passages with document context, evidence-set members | 38 | 6,499 | $0.482 | 3,043 (low; "links" matches are evidence links) |
| assessor | criteria with omitted counts, evidence, refs, discovery summary, unread link offers, execution block, investigations | 35 | 17,070 (max 17,282) | $0.107 | 9,257 incl. addenda (~57%) |
| writer | question, criteria, evidence, already-stated, part; or statements for consolidation | 17 | 12,238 | $0.734 | 4,107 (~5%) |
| search (Tavily) | — | 165 | — | **$2.640** | — |

Observations:
- **Searches dominate spend** (about 64% of these runs). Repeated near-duplicate searching is
  the most expensive failure mode; preventing it is worth more than any prompt reduction.
- The **assessor request is the largest per call** and the most mixed: evidence plus discovery
  history, link offers, execution context and investigations. In the latest live request: 86
  evidence items with 74 distinct claim texts, and 873 omitted criterion-evidence associations.
- The extractor, verifier and writer requests are purpose-specific; no reduction is needed
  beyond existing bounds.

## 7. Safety and integrity mechanisms that must remain

| Mechanism | Where |
|---|---|
| Hard ceilings and pre-dispatch admission with worst-case bounds | `ledger` (`model_bound`, exposure), `caller` |
| Protected report reserve and report dispatches; never lent to children | `ledger`, `programme.allocate` |
| Idempotent operation keys, receipts, replay without re-dispatch | `caller.identity`, `repository.dispatch_key`, receipts |
| Interrupted-operation charging and totals rebuilt from rows | `repository.charge_interrupted`, `Ledger.absorb/reopen` |
| Brief fingerprint check on resume; frozen source policy hash | `repository.open`, `policy_digest` |
| Source permissions, retention rules, withheld content | `policy`, `retain`, `corpus` |
| Safe fetching (addresses, redirects, DNS, schemes), robots.txt | `adapters`, `services.retrieval`, `services.robots` |
| Structural evidence validation; verification before use; reuse provenance | `extract`, `verify`, `corpus`, `knowledge` |
| Integrity re-hash and quarantine; `IntegrityViolation` stop | `knowledge.quarantine_broken`, `errors` |
| Child admission persisted before dispatch; crash recovery | `programme.admit/complete/recover` |
| Human authorisation for child spend | `investigations`, CLI `investigation …` |
| Business and disposable database markers; backups (operational scripts) | `scripts/check_business_env.py`, `backup_business.sh` |
| No patching of pipeline internals in tests | `tests/pipeline/test_no_internal_patching.py` |

## 8. Proposed simplified lifecycle (proposal)

```
run(brief)                                     loop.run (unchanged entry point)
  open/resume; recover current child           Repository.open, programme.recover
  programme without tasks → plan programme     planner, explicit (programme only)
  each round:
    refresh children and ownership             programme.refresh
    process retained work; reintegrate         _process, programme.reintegrate
    execute work in fixed order:               code
      1 pending links   2 carried queries for owned criteria   3 authorised children
    assess if evidence changed                 assessor, narrowed (§9.1)
    work ledger per criterion                  code (§9.3)
    researchable gaps without work → plan      planner, explicit (§9.2), bounded
    stop rule from the ledger                  code (§9.4)
  final reassessment if children changed evidence   _reassess
  report + outstanding work                    write, code-rendered section
```

## 9. Proposed changes (proposal)

### 9.1 Narrow the assessor
Keep per criterion: `state`, `answer`, `evidence_refs`, `gaps`, `further_search_value` with
reason; add `needs_human_input` with reason. Remove: `next_queries`, `intent`, `follow_links`,
`investigations`, `continuations`, `proposal_note`; remove the discovery summary, link offers,
execution block and investigation details from its request (child coverage stays as evidence
context). Deduplicate evidence items with identical normalised claim text (merging criterion
ids and refs) and use the room for omitted associations.

### 9.2 Make planning explicit
One planner operation, invoked by code (a) in round 0 and (b) when the work ledger shows
researchable gaps without work, bounded by a per-execution replanning limit. Input: gaps with
criterion ids, `plan.continuation` content (already bounded), link offers, investigation
inventory, available actions and remaining resources. Output: queries tied to criteria; link
choices (recorded with the existing `follow.record_choices`); in programmes, task proposals and
continuations (validated with the existing `programme.check/consider`); and a disposition for
every gap it does not plan for (`established`, `needs_human_input`, `unresolvable` + reason).
Open decision for Phase B: link selection could instead stay with the assessor as "leads"; the
planner placement delays newly offered links by one cycle when other work exists.

### 9.3 Work ledger (new module, about 150 lines)
A pure function over stored data (latest assessment, carried queries, link states, unextracted
passages, children, search history, planner dispositions) classifying each criterion as
`answered`, `pending_work`, `needs_planning`, `awaiting_approval`, `awaiting_input`, `blocked`
or `exhausted`. Research aims are identified by code: criteria + approach (broad, `site:` host,
link), the existing deterministic key in `intents.py`; free-text labels are dropped. Progress per
criterion per round = new verified evidence links for that criterion or a state improvement;
`exhausted` = no-progress limit reached and the last replanning added nothing new.

### 9.4 Stop rule in code
`answered`, `sufficient` (current `_sufficient` with its guards), then, when no `pending_work` or
`needs_planning` remains, the most specific of `awaiting_approval`, `awaiting_input`, `blocked`,
`exhausted`; resource, provider, integrity and cancellation unchanged; `max_rounds` stays a
ceiling. `no_useful_action` and `children_proposed` are retired for new runs (historical values
still render). Approval is requested only after authorised work in the round has run.

### 9.5 Programme scheduling
`programme.eligible` adds dependencies (`task_dependencies`, as `TaskRepository.eligible` does)
and recorded `priority`, with a stable tie-break. No model call orders approved tasks.

### 9.6 Reporting
An "Outstanding work" section rendered from the ledger (classification and next dependency per
criterion), also in the programme summary. Synthesis unchanged.

### 9.7 Central execution policy
Collect `COOL_AFTER`, `COOL_ROUNDS`, `JACCARD`, `OFFER_COUNT`, `SELECT_LIMIT`, `MAX_ATTEMPTS`,
`SUFFICIENT_FROM_ROUND`, `REINTEGRATION_FACTOR`, `REINTEGRATION_DISPATCHES`, `MIN_USD`,
`MIN_SECONDS`, `MIN_DISPATCHES`, `CONTINUATION_CHARS`, `MAX_ALREADY_STATED`, plus new
replanning and no-progress limits, into one frozen structure with defaults, shown in the dossier.

### 9.8 Consolidate relations between executions
Represent follow-ups as programme children (a follow-up brief becomes a one-child programme or a
child of an existing programme), keeping `parent` loading only for historical runs. Decide in
Phase C after the programme path is validated live.

## 10. Keep, change, remove inventory (proposal)

| Component | Lines | Decision |
|---|---|---|
| `ledger`, `caller`, `policy`, `retain`, `adapters`, `boundary`, `corpus`, `repository`, `knowledge`, `links`, `context`, `packing`, `errors`, `stage` | ~3,900 | keep (remove `Scope` support, ~50 lines, in Phase F) |
| `extract`, `verify` | 636 | keep |
| `discovery` | 406 | keep; queries come only from the planner |
| `follow` | 404 | keep; choices recorded from the planner (or assessor, §9.2) |
| `outcomes` | 600 | keep; summary goes to the planner instead of the assessor |
| `intents` | 237 | change: drop label matching, keep deterministic key and productivity |
| `assess` + prompts | 382 + 9.3k chars | change: narrow (§9.1) |
| `plan` + prompt | 148 + 2.2k chars | change: second entry, gaps, links, tasks, dispositions |
| `loop` | 503 | change: order, ledger, stop rule; remove `reconsider` |
| `programme` | 945 | change: dependencies and priority; proposals from planner; `record_decomposition` becomes the plan record |
| `investigations`, `brief`, `brief_file` | 1,113 | keep; `brief_file` follow-up path changes with §9.8 |
| `write`, `outcome` | 1,034 | small change: outstanding work, stop reasons |
| new work-ledger module | ~150 | new |
| `providers/openai.strict_schema` | 15 | move into `pipeline/adapters` (breaks the transitive dependency on budgets and accounting) |
| `services/tasks.transition` | ~25 | move into `pipeline/investigations` |
| `agents/answers` → `agents/schemas.ResearchGap` | 1 class | move the class into `agents/answers` |
| `workflow/engine.py`, `workflow/investigation.py` | 3,002 | remove (Phase F) |
| `services/strategy`, `assessments`, `reviews`, `planning_context`, `runtime`, `run_diagnostics`, `decisions`, `budgets`, `operation_exposure`, `accounting`, `reconciliation`, `providers/openai` (rest), `providers/billing` | ~4,400 | remove (Phase F), after confirming each export or report that reads their tables still renders from stored rows |
| `services/reporting`, `research_exports`, `documentation`, `documentation_rendering`, `importing`, `documents`, `knowledge` (services) | ~1,800 | decide per feature in Phase F (exports of historical strategic runs; project documentation was to be kept) |
| CLI strategic groups (`run`, `plan`, `review`, `budget`, `assessment`, `task`, `domain`) | ~800 of 1,307 | remove with Phase F |
| `langgraph`, `langgraph-checkpoint-postgres`, checkpoint schema setup | dependency | remove with Phase F |
| strategic tests (top-level and `test_strategic_tasks.py`) | ~3,000 | remove or replace with export/render tests |

Estimated net change: Phases B–D about +450 / −350 pipeline lines (the ledger module, planner
extension and stop rule added; assessor fields, label matching, `reconsider`, decomposition
recording removed); Phase F about −8,000 source and −3,000 test lines. Strategic tables are
kept (history); no migration drops them.

## 11. Phases and validation (proposal)

| Phase | Content | Offline acceptance |
|---|---|---|
| B | planner second entry with dispositions; proposals and link choices via the planner; work ledger; follow-up-as-child design | every researchable gap ends a round with work or a recorded disposition; planner not called while work exists; replanning bounded; simple briefs byte-identical requests except the planner |
| C | execution order (authorised children before any approval stop); dependencies and priority; code stop rule; central execution policy; dependency decoupling (§10 moves) | proposal plus authorised child in one execution runs the child; no `no_useful_action`; `exhausted` after the no-progress limit; resource stops never reported as sufficient |
| D | narrowed assessor and request; evidence deduplication; outstanding-work section | assessor request contains no operational fields; deduplication keeps refs and criteria; reports list next dependencies |
| E | live: one full-mode programme execution with an authorised child and explicit planning | research usefulness scored separately from operation |
| F | retire the strategic controller, its services, CLI groups and LangGraph (separately approved) | historical exports, reports and documentation render from stored rows; suite, ruff, mypy |

Each phase: full suite, ruff, mypy, historical fingerprints unchanged on a disposable copy.

## 12. Risks and open questions

- **Planner load and quality.** More planner calls (bounded) and more responsibility; its input
  is already bounded by `plan.continuation`. Cheapest model profile.
- **Link-selection placement** (§9.2).
- **`blocked` vs `exhausted`** depend on planner dispositions and must agree with the
  unreachable-source records.
- **`further_search_value`** remains a model judgement feeding sufficiency, guarded by code.
- **Phase F scope:** exports and documentation read strategic tables; which of them the business
  still needs is a product decision, not a technical one.
- **Not verified in this audit:** runtime behaviour of the strategic controller (it was not run);
  reachability is static (imports), so dynamic uses through configuration were checked only by
  name search.

## 13. As built: Phases B–D (offline)

Implemented in `d32ca46` (code and updated tests) and `cc6cdf4` (regression
tests). Simulated providers only; nothing here shows how live models behave.

**Responsibilities now**

| Responsibility | Before | Now |
|---|---|---|
| Searches, link choice, proposals, continuations | assessor (and planner in round 1) | planner, called by code |
| When to plan | planner once; assessor every assessment | code: gaps needing planning, or new unread links for open gaps |
| Gaps | free text in assessments | code-owned ids (`G-` + hash of criterion key and text), restated by label |
| Repetition control | model-invented intent labels, lexical merging | approaches: gap ids, broad or `site:` host, language |
| Stop | `no_useful_action`, `sufficient` from assessor values | derived from gap statuses |
| Children | run inside the round, after the programme's work | run first in every round |

**Statuses and stop.** Each gap is pending (work to run, or ran and awaiting
assessment), needs planning, awaiting approval, awaiting input, deferred,
blocked or exhausted. Research continues while any gap is pending or needs
planning. Otherwise the stop is sufficient only when every criterion is answered,
then the first of: awaiting approval, awaiting input, deferred, blocked,
exhausted. A further search value of none, a planning limit, refused sources and
human input never produce sufficient.

**Planning limit.** A gap planned `PLAN_ATTEMPTS` (3) times without meaningful
progress is exhausted, with the reason recorded, and its queued work is dropped.
Progress is gap-specific: verified evidence from documents the gap's own searches
and links retained, cited by the assessment of its criterion; evidence another
gap's work found does not count. A planner reply that leaves gaps without work
gets one correction naming them; still unaddressed, they are recorded as a
planning limitation. The count is kept across executions: a new execution may
plan an exhausted gap once more, up to `MAX_ATTEMPTS` (6) plannings in all. The
planner may divide a gap too broad to act on into two to four narrower gaps,
once; the parts keep its queued work and see its earlier approaches.

**Persistence.** The plan is saved after planning, before dispatching work (gaps
marked worked) and at the end of each round, so a resumed run neither plans
again nor repeats work. A later execution continues the plan of the same
investigation; earlier runs without a plan contribute their unsent queries.

**Research history and children (research-efficiency).** The planner request is
packed by fixed priorities. Mandatory parts are never dropped (a request that
cannot hold them fails loudly): question, criteria, scope, source scope and
permissions, available actions, gaps, investigations and pending work. Research
history then has up to 40% of the context: each gap's approaches (newest three
searches per approach, at most 1,500 characters per gap, productive approaches
dropped before unproductive ones), each child's research (its outcomes before
its older searches), and, under each criterion with open gaps, its other earlier
searches. Unread links come next; the discovery statistics take what is left.
Earlier executions' searches are listed once, not again in the discovery summary,
and whatever is cut is counted. Queued work is revalidated before dispatch: work
of a resolved gap or a gap with a disposition leaves the plan (its links are
released), and a search carried from an earlier execution is held back when its
approach or site was cooling right after it was last tried; the gap is planned
again, with that `earlier_state` in view. After a
child runs, the programme criteria it informs are reassessed (a `refresh`
assessment, not a round) before the programme plans, and each child that ran
carries a bounded `research` block: its searches with outcomes and, per criterion,
what it established and could not establish. Retention reuses identical content
behind redirects and same-site URL variants and records those URLs as aliases;
link offers come only from documents relevant to the criteria with open gaps.

**Removed.** `intents.py`; `ProgrammeAssessment` and `QueryPlan`; assessor
discovery, link and execution context; `continuation()` in the planner;
`_sufficient` and its round threshold; the decomposition record and its dossier
section. Follow-up consolidation into the programme-child mechanism is deferred
(requirement 12).

**Size.** Python in `pipeline/`: +1,322 / −791 lines (net +531; 10,394 → 10,925).
Prompts: +102 / −142. The estimate was +450 / −350. The difference is mostly the
plan ledger itself (`work.py`, 334 lines: gap identity, statuses, dispositions,
outstanding rows), the correction attempt and dispositions in the planner, and
saving the plan inside the round for crash recovery. Tests: +1,023 / −481,
including 13 new.

**Known limits**
- Gap progress is attributed only to documents a gap's own search or selected link
  newly retained. Evidence from a stored document reused through a redirect or URL
  variant, a document made eligible again for a follow-up, a known URL, or a child
  investigation's reintegrated findings is not credited to any gap.
- A gap the assessor restates in new words without naming the gap it continues is
  a new gap: its unsuccessful-planning count starts again (its earlier searches are
  still listed under its criterion).
- Link offers judge a document reached by a link through that link's selection
  only when the document's final URL equals the link's URL (no redirect).
- After a child runs, the criteria it informs are assessed twice in that round: before
  the programme plans and in the round's own assessment.
- The final reassessment after children (`_reassess`) does not update the plan.
- The planner runs at most once (plus one correction) per round.
- Children run in a fixed order, without dependencies or priorities.
- Retry and no-progress constants are not yet in one policy structure.
- Progress is new verified evidence for the gap's criterion, not for the gap.

## 14. Phase F: retirement of the strategic controller

Phase F removed the strategic controller on branch `strategic-retirement` (from `95df2e1`).
It removed only what the factual pipeline already replaces (§4) and used the §10 inventory
as the plan. Each module's CLI and runtime users were checked before deletion, not only
static imports. Historical tables, rows and artifacts are untouched. No migration was added
and nothing was dropped.

### 14.1 Removed

| Removed | Lines | Replaced by |
|---|---|---|
| `workflow/engine.py`, `workflow/investigation.py` (LangGraph graph, scheduling, waves, scoped task runs) | 3,002 | `pipeline/loop`, `programme`, `investigations` |
| `services/strategy`, `planning_context` (Director plans, plan repair) | 676 | `pipeline/plan`, `work` (persistent research plans) |
| `services/assessments`, `decisions`, `knowledge` (completion proposals, decision records, strategic knowledge views) | 561 | assessor, `_complete`, `pipeline/knowledge` |
| `services/reviews` (human-review gates, graph interrupts) | 266 | `investigation approve/authorise/...` |
| `services/budgets`, `operation_exposure`, `runtime` (reservations, exposure, active time) | 573 | `pipeline/ledger` |
| `services/run_diagnostics` | 258 | dossier, `run export-research` |
| `providers/openai`, `dispatch`, `base`, `diagnostics`, `usage` (structured provider with reservations) | 624 | `pipeline/adapters`, `caller` |
| `contracts.py`, `agents/schemas.py` (strategic contracts and schemas) | 157 | pipeline schemas |
| 10 strategic prompts (`director`, `critic`, `synthesis`, `acquisition_*`, `verifier*`) | 39 lines, 15.5k chars | `pipeline/prompts/*` |
| Strategic parts of `services/accounting` (reservation estimates, task and execution components, dispatch counters) | 656 | `pipeline/ledger` |
| Strategic parts of `services/tasks` (eligibility, retries, dependencies, cycle checks) | 219 | `programme.eligible`; `transition` moved to `pipeline/investigations` |
| `repository.Scope`, `INVESTIGATION` output key, `run(scope=...)`, `task_id` threading in `corpus`/`extract`/`knowledge` | ~150 | children run as their own pipeline runs |
| Strategic answer contracts in `agents/answers` (assessments, reviews, synthesis batches) | 98 | pipeline schemas |
| Orphaned helpers: `config_snapshot`, `configuration_review_hash`, `enqueue_wave_documentation`, `ProvenanceViolation` | 73 | (no remaining user) |
| `Settings.checkpoint_url`, `prompt_dir`, `langsmith_tracing`, `allow_sensitive_tracing` | 24 | (unused) |
| CLI: `run start/resume/pause/completion/diagnostics`, `review list/resolve`, `plan list/show/repair`, `assessment list`, `task add`, `budget show`, `budget reconcile` (already broken: it imported a missing module), checkpoint setup in `db init` | 342 | `pipeline run`, `investigation ...`, `run export-research`, `budget summary` |

**Moved, not removed.** `strict_schema` moved to `pipeline/adapters`, `transition` and
`TRANSITIONS` to `pipeline/investigations`, and `unique_receipts` to `services/accounting`.
`run cancel` was rewritten without the engine. It locks the run, cancels a waiting
programme's child through `pipeline.investigations.cancel`, and records `human_cancelled`
and an audit event. `services/reconciliation` keeps its historical budget check
(project, run and task budgets must exist) inline instead of through `BudgetManager`.

**Dependencies removed:** `langgraph`, `langgraph-checkpoint-postgres`, `langsmith` and
`psycopg[binary,pool]`. Together with their transitive packages, `uv.lock` lost 29 packages
and 515 lines (langchain-core, langgraph-*, langsmith, psycopg*, orjson, ormsgpack, requests,
tenacity, zstandard and others). The checkpoint schema is no longer created by `init-db.sql`,
`migrations/env.py`, `make test-db` or `db init`. An existing `checkpoints` schema is left
in place.

### 14.2 Size

| | Before (`95df2e1`) | After | Change |
|---|---|---|---|
| `src` Python | 25,260 lines, 85 files | 17,624 lines, 65 files | −7,636 (−30%) |
| `src` prompts | 348 lines, 17 files | 309 lines, 7 files | −39 (−15.5k chars) |
| Tests | 12,851 lines, 49 files | 10,739 lines, 42 files | −2,112 (−16%) |
| CLI commands | 55 | 41 | −14 |
| `cli.py` | 1,307 | 965 | −342 |
| `pipeline/` Python | 10,925 | 10,829 | −96 (scope support only) |

The §10 estimate was about −8,000 source and −3,000 test lines. Source came in close. Tests
came in lower because tests protecting retained functionality were kept or rewritten
(14.4), not deleted.

### 14.3 Retained

- **The factual pipeline** is unchanged apart from removing the scope support: plans,
  gaps, programmes, child execution and authorisations, permissions and robots, evidence
  verification, recovery, the ledger and its financial safeguards.
- **Project configuration and import:** `project create/schema/validate`, seed tasks,
  domains and documents.
- **Historical records:** every table stays mapped. Historical runs remain readable through
  `run status`, `task list/show`, `export` (project register, history and usage) and
  `run export-research`.
- **Financial views and reconciliation:** `budget summary` covers both historical and
  pipeline usage rows. `budget adjust`, `provider-usage`, `reconcile-generation` and
  `reconcile-search` still revise historical charges without editing original rows.
- **Project documentation:** the `documents` commands, templates, policies and rendering.
- **Model profiles and catalogue checks:** `models check`, `providers/billing` and
  `catalogue`.

### 14.4 Validation (offline, disposable databases, simulated providers)

- **Tests removed:** tests of the retired mechanisms only: planning, canonical operations,
  operation exposure, runtime, completion contracts, settled-export resume, the strategic
  bridge, and the paid `live` test with its fakes.
- **Tests kept or replaced:**
  - historical export (now without the engine);
  - financial integrity: receipt identity, delayed generation and search reconciliation,
    approved adjustments, and a new summary over mixed historical and pipeline charges;
  - project import and manifest validation (moved out of the planning tests);
  - the CLI surface;
  - a new `run cancel` test.
- **Fresh database:** `make test-db` and `db init` on a new disposable database migrate to
  head without creating a checkpoint schema. `doctor` passes and reports that no provider
  requests were made.
- **Historical compatibility:** two disposable copies were used, one of an earlier
  acceptance database (3 projects, 7 historical strategic runs with reviews and documents)
  and one restored from the latest business backup (8 runs, including both Phase E runs).
  On both, the retained read-only commands were run with the pre-removal and the
  post-removal code: project list, task list, budget summary (project and per run),
  documents, domains, investigations, `export` (Markdown and JSON), `run status` and
  `run export-research` for every run. All 75 invocations had identical exit codes and
  stdout (apart from output paths). Exports were byte-identical, and every
  `export-research` tree was identical file for file.
- **Pipeline behaviour:** the Phase E dry run was repeated five times with each version.
  It is a simulated programme with an authorised child and reintegration, run on a
  disposable restore of the pre-Phase-E backup. Fingerprint, stop reason, rounds,
  searches, fetches and the planner/assessor/writer call order were identical. Spend
  ($0.1922–0.1928) and evidence counts per assessment varied within the same ranges in
  both versions. That variation comes from concurrent extraction order and predates
  Phase F.
- **Scripts:** every `research_engine` import in the remaining scripts still resolves.

### 14.5 Remaining duplication and leftovers

- **Strategic configuration sections** remain in `Configuration` so that existing YAML and
  execution profiles still validate (historical run snapshots refer to them):
  - `limits`, `workflow`, most of `research` and `accounting`, and
    `acquisition.question_driven` are no longer read by any execution.
  - Still read: `agents`, which supplies the pipeline's default role models
    (`brief_file`); `accounting.search_usd_per_credit`, by search reconciliation; and
    `research.source`, by `doctor`.

  Removing the unread parts needs a configuration migration.
- **`project_config` strategic fields** (planning, objectives as tasks, approval gates)
  still validate and import, but nothing executes them any more.
- **Documentation policy:** wave and decision milestones (`strategic_wave_interval`,
  `decision_proposed`) are now inert. Rendering of stored records still works.
- **Historical tables** (`budgets`, `human_reviews`, `investigation_plans`,
  `research_assessments`, `decisions`, `findings` and others) stay mapped in
  `db/models.py`. Exports read them.
- **Two budget mechanisms:**
  - Historical reconciliation still requires `budgets` rows, so `budget adjust` cannot
    revise pipeline usage rows (true before Phase F as well).
  - Pipeline spending is enforced only by the ledger.
- **`db init` and `db migrate`** are now the same operation. Both are kept for
  compatibility with existing scripts and documents.
- **Code that was already unused before Phase F** (not strategic, left alone):
  `services/retrieval.Retriever` and `services/document_text.DocumentProcessingError`.
- **Historical design documents** (`docs/planning-and-strategy.md`, `workflow.md`,
  `budget-accounting.md`, `canonical-engine.md` and others) still describe the retired
  controller as it was. The operating documents (README, `cli.md`, `testing.md`,
  `development.md`, `configuration.md`, `troubleshooting.md`, `project-layout.md`, the
  business database runbook and `.env.example`) were updated.
- **Untracked fixtures:** `tests/fixtures/` (untracked, private) still holds recorded
  inputs of retired tests next to the M3 replay inputs used by
  `test_research_quality.py`.

### 14.6 Final check results

- ruff check and format: pass.
- Strict mypy: no issues in 65 files.
- `uv lock --check`: pass (50 packages).
- Suite on the disposable `research_test` database: 395 passed, 3 skipped (445 passed and
  4 skipped before the removal).
- Without a database: 222 passed, 176 skipped.
- No paid calls were made. The business and production databases are unchanged (same
  revisions, run counts, spend and latest audit events).

## 15. Phase E outstanding defects (recorded for prioritisation, not fixed)

Phase E (one live programme execution with an authorised child) validated the
deterministic execution architecture:
- authorised child execution;
- resource accounting;
- knowledge reintegration;
- persistent plans and gap management.

Research efficiency and research intelligence were only partly accepted. Autonomous
decomposition is unvalidated. The following defects were observed and deliberately left
unfixed.

1. **Historical search omission.** The planner does not see the searches of earlier
   executions of the same investigation. Of 15 searches flagged as near-duplicates of
   earlier ones, 11 were genuine repeats.
2. **Parent–child search overlap.** After a child runs, the parent's planner is not told
   what the child searched or covered. The parent then repeats the child's lines of
   inquiry on criteria it still owns.
3. **Criterion-level progress resets.** A gap's attempt count resets whenever its
   criterion gains evidence from other gaps. An unproductive gap, for example one whose
   only sources are refused by robots.txt, then stays in planning indefinitely instead
   of being exhausted.
4. **Redirected URL duplication.** The retained-URL check runs before fetching, on the
   search result's URL. A result that redirects to an already-retained canonical URL
   (for example a missing trailing slash) is fetched, extracted and verified again.
5. **Overly broad gap definitions.** Some gaps span a whole class of sources or
   questions, so no single round can close them. They stay open with "high" further
   search value, and the run stops on `max_rounds` rather than on sufficiency.
6. **Off-scope historical links.** A child's planner was offered, and chose, historical
   project links outside the child's scope.
7. **Reporting:**
   - the same subjects recur across sections;
   - a source from outside the target jurisdiction is cited;
   - the project's own website appears as an opportunity;
   - dossier counts are programme totals (parent plus child), not per-run figures.

## 16. Execution safety (13 December 2026, offline)

Three backend corrections ahead of the dashboard and worker. They were validated on
disposable databases with simulated providers. No paid research was run and the
business database was not migrated.

**No automatic superseding.**
- A new run is refused (`RunRefused`) while the project has an unfinished top-level
  run. The message names that run and its status.
- A person resumes the run, or cancels it with `run cancel`, first.
- Opening a run, new or resumed, takes the project row lock (`FOR NO KEY UPDATE`), so
  concurrent starts are decided one at a time.
- A violation of the one-active-run index, from any writer, becomes the same refusal.
- A waiting programme's authorised child still starts, and recovery is unchanged.

**Execution ownership** (`runs.owner`, `owner_heartbeat_at`, `owner_expires_at`;
migration `8d4f2b6a1c37`, additive and nullable).
- Each top-level `pipeline.loop.run` call is one driver:
  - it gets an owner identity (host, process, random);
  - it renews its leases every 60 s and releases them when it stops;
  - the lease lasts 300 s, judged by database time.
- Opening or resuming acquires ownership in the same transaction. A resume is refused
  (`ExecutionOwned`) while another driver's lease is live.
- After expiry, a resume takes the run over. The previous driver's unsettled
  dispatches are first charged at their bounds and marked interrupted, so an
  ambiguous paid call is never sent again blindly.
- Every dispatch (`begin`) and every save, finish and programme transition (`lock`)
  checks for a live lease held by its own driver. A stale driver gets `OwnershipLost`
  and stops.
- A stale driver's late receipt is recorded but never charged twice. It does not
  write the run's active time.
- A programme run and its child run share one owner:
  - a child opens or resumes only under its waiting programme's live owner;
  - resuming the programme after expiry takes the child over with it;
  - the heartbeat renews both rows together.
- `run cancel` works whatever the owner. It clears the owner, so the old driver stops
  at its next dispatch or save.
- The CLI uses this mechanism through `loop.run`. A future worker must call the same
  `loop.run`, or the same `Repository` with one owner per execution.

**Investigation identity for every brief.**
- A standalone brief (no programme section) is an investigation task with
  `role="standalone"`.
- Its key is the question, criterion keys, jurisdiction and languages. Limits,
  budgets, models and mode are not part of it.
- `previous_plan` continues only the same investigation. The fallback to the
  project's latest run is removed.
- A historical run without an investigation is associated only when its question and
  criterion keys are exactly this run's, and it is neither a programme nor a child
  run.
- Evidence, search history and criterion assessments, which are keyed by criterion
  text, stay shared across the project.
- Starting a standalone brief reopens its investigation if it was set aside. One a
  person cancelled stays cancelled.

**Regression tests:** `tests/pipeline/test_execution_ownership.py` covers:
- refusal, and concurrent starts;
- translation of an index violation into the refusal;
- concurrent resumes, both while the lease is live and after expiry;
- heartbeat;
- stale-owner rejection of dispatch, saves, settlement and finish;
- release on stop;
- cancellation;
- parent–child recovery through the programme owner;
- investigation A, then B, then A again;
- identical criterion labels across investigations;
- knowledge reuse without plan contamination;
- historical association.

**Known limits.**
- The heartbeat is an asyncio task in the driver process. If the event loop is
  blocked for longer than the lease, the run can be taken over, and the stalled
  driver then stops at its next dispatch or save.
- A provider call already in flight at takeover is not cancelled. It is charged at
  its bound and its result is discarded.
- A heartbeat that fails on a database error is not retried. The lease then expires
  and the driver stops.
- Historical association cannot tell apart two historical investigations with the
  same question and criteria but a different jurisdiction or language set: run
  settings did not record those.

