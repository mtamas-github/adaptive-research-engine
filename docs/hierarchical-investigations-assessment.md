# Hierarchical investigations: architecture and design

**Status:** Revision 3. The direction was approved on 11 December 2026; the amendments below are resolved. Offline implementation of P1–P3 is approved. | **Baseline:** `controller-replacement` at `a72553f`

**Requirement:** support research programmes (a broad objective with bounded child investigations) by composing existing components. No new controller layer, no duplicated state, no new agents, no domain logic. A simple investigation runs exactly as it does now.

**Decisions so far:**
- **Approach C.** Running a child investigation is one more action of the existing factual loop.
- **Each child execution is its own pipeline run.**
- **The persistent identity of an investigation is a task row.**
- **Knowledge is shared project-wide**, and child findings return to the parent through the existing reuse mechanism.
- **Retiring the strategic controller** is a separate step that needs explicit approval.

Revisions 1 and 2 covered the analysis of the current architecture and the comparison of approaches A, B and C; their conclusions are summarised in §11. This revision is the design to implement.

---

## 1. Concepts and where they live

| Concept | Meaning | Stored in |
|---|---|---|
| **Investigation** | A persistent research objective: question, criteria and scope | `ResearchTask` row, `provenance.kind = "investigation"`, role `programme` or `child` |
| **Execution** | One attempt at an investigation | `ResearchRun` row; `settings.investigation_task` names the task |
| **Criterion knowledge** | Verified claims and assessments, shared across the project | Existing claims, evidence and `round_assessed` events, keyed by `criterion_key` |
| **Ownership** | Which investigation is responsible for researching a scope | A child owns its own question and criteria; optionally it **takes over** named parent criteria (§3) |
| **Contribution** | Which parent criteria a child's findings inform | The child criterion's existing `parents` field (`contributes_to` in the brief file) |
| **Authorisation** | Permission for exactly one child execution, with an amount | `task.provenance.authorisations` (§6.4) |

**Simple investigations are unchanged.** A brief without a `programme` section creates no investigation task, keeps its fingerprint, and runs and reports as now, apart from the report layout in §8.

---

## 2. Four separate axes

| Axis | Question | Values | Set by |
|---|---|---|---|
| **Execution status** | Did this attempt finish? | Run status `running`, `waiting` (**new**), `completed`, `cancelled`, `failed`; stop reason (`StopReason`, plus `CHILDREN_PROPOSED`) | The pipeline |
| **Research coverage** | How well is the objective answered now? | `sufficient`, `partial`, `exhausted`, `not_assessed` (derived, §2.1) | Derived from stored assessments at the end of every execution |
| **Scheduling eligibility** | May the next programme execution run this child? | Yes only when the task is `pending`, an unconsumed authorisation exists, and the child hasn't already run in this programme execution | Derived; never stored |
| **Lifecycle (persistent)** | Is the objective open? | Task status: `pending` (open), `running` (an execution is active), `blocked` (waiting for a person, with `blocked_reason`: `proposal`, `awaiting_input` or `access_blocked`), `deferred`, `cancelled`, `completed` (closed), `failed` (an execution failed technically) | **Only a person** closes, defers, cancels, blocks or reopens. Automation moves only `pending` ↔ `running` (and `running` → `failed`), and creates proposals as `blocked` |

**This resolves the contradiction in revision 2.** A child is never closed automatically. After any execution it returns to `pending`, with its coverage recorded and, when the coverage is `sufficient` or `exhausted`, a `ready_to_close` flag for a person. It can't run again automatically, because its authorisation is consumed (§6.4).

**Where each research outcome is represented:**
- **Sufficient, partial, exhausted:** coverage.
- **Deferred:** lifecycle.
- **Blocked, human input needed:** lifecycle (`blocked`, with its reason).

Automation can't reliably infer "access blocked" from the assessor's free-text reasons, so it shows the reason for a person to classify.

### 2.1 Derived coverage

Computed from the latest criterion states of the **full** brief, delegated criteria included:

| Coverage | Rule |
|---|---|
| `not_assessed` | No current assessment exists for some criterion |
| `sufficient` | Every criterion is answered and current, and for a programme, no child is `running` or eligible to run |
| `exhausted` | Not sufficient, and every criterion that isn't answered has further-search value `none`, and no child is running or eligible |
| `partial` | Anything else, including any programme whose child is running or eligible to run |

An empty set of active criteria (everything taken over) never makes a programme sufficient: sufficiency is judged over all its criteria and its children.

---

## 3. Research ownership versus knowledge relationships

- **A child owns its own question and criteria.** The parent never researches a child's criteria.
- **Contribution:** each child criterion may contribute to one or more parent criteria. Several children may contribute to the same broad parent criterion. Contribution is a **knowledge** relationship: it decides which parent evidence the child may reuse and where the child's findings are reintegrated. It transfers no responsibility.
- **Taking over:** a child may also take over named parent criteria. While that child is open (status `pending`, `running`, `blocked` or `failed`), the parent does no research for those criteria: no searches, link selections or extraction, and its queries naming only taken-over criteria are dropped. At most one open child may take over a given parent criterion.
- **Overlap without takeover:** the parent's assessor receives each open child's question, criteria, status and coverage as labelled context, so it doesn't propose research the children already own. Search and URL deduplication across the project prevents exact repeats.
- **Documents retrieved by a child** aren't extracted by the parent's ordinary extraction. They reach the parent only through reintegration (§4.2), so a document is never processed twice for the same purpose.
- **Implementation:** research stages work on a view of the brief limited to the parent's active criteria. Assessment and the report always use the full brief. The stored fingerprint always comes from the full brief (assumption A1, confirmed).
- **When every parent criterion is taken over,** the parent does no discovery. It still reintegrates, assesses and reports.

---

## 4. Knowledge reuse

### 4.1 Parent → child (existing; validated live in follow-up 1)

- The child's contributed parent criteria become its `parents` keys.
- The extractor is offered verified claims from documents that supplied verified evidence for those criteria, and reuses only claims that serve the child's criteria. Reused claims keep their exact evidence links and carry `reused_from`. Nothing is verified again.
- The planner gets the parent's findings as labelled background, never as evidence.

### 4.2 Child → parent: incremental reintegration

**When:** after every child execution, whatever its coverage (partial, exhausted, or with blocked gaps). It doesn't wait for the child to close.

**How:** the existing follow-up machinery, applied in reverse. For each parent criterion P that a child contributes to:
- **Eligible documents:** documents with verified evidence for any contributing child criterion (the existing `eligible_documents` rule, with the child keys as source keys).
- **Extraction:** for P only.
- **Reuse offers:** the extractor is offered the child's verified claims (`verified_claims`) and decides claim by claim whether each serves P:
  - **Reused:** copied with its exact evidence (passage, document version, excerpt, verdict, context) and `reused_from`. Not verified again.
  - **Irrelevant:** left out.
  - **New claims from the same passages:** verified normally.

**Idempotent and incremental:** a passage marked `extracted_for` P is never processed for P again, so a repeated or interrupted reintegration does only the remaining passages. A later child execution adds only its new documents.
- **Limitation:** a later claim on a passage already processed for P isn't offered again.

**Resources:**
- **Money:** each child allocation leaves 15% of the allocation free in the parent's research share for reintegration (§6.2).
- **Bound:** in follow-up 1, the child's verified evidence cited 85 passages (243,000 characters): one extractor pass, about $0.03 (A11).

**Recovery:** reintegration is a queue derived from rows, so a crash during it is resumed by the next round or execution.

### 4.3 Parent resolution for a child of an active parent

- **Manual follow-ups keep today's rule:** the parent run must be finished, with a matching fingerprint.
- **A child execution is valid only when:**
  - its parent run is `waiting`;
  - the parent's `settings.current_child` names this run id and this brief fingerprint;
  - both are in the same project.
- **The child brief is derived in code** from the parent brief, the child specification and the admitted allocation. It is saved on the parent before the child run is opened, and re-derived on resume and checked against the saved fingerprint (A2: no deserialiser is needed).

### 4.4 Isolation from unrelated project work

A child is its own run, so run-scoped state is already separate:
- spend and counts;
- interrupted charges;
- active time;
- carried queries;
- discovery attribution, cooling and intent streaks;
- `document_eligible` events.

Fixes required by the assumption checks:

| Queue or record | Today | Change |
|---|---|---|
| Verification queue (`pending_links`) and "links still unverified" | Project-wide | Only links of claims serving the view's criteria. A verification set is one claim in one document, so the whole set stays together (A5) |
| Selected links (`link_states.criterion_ids`) | Criterion **ids**, which repeat across briefs | New rows store criterion **keys**; old rows with ids are read as before. Pending links are filtered to the view's criteria (A3) |
| Search allocation counts | By criterion id across all runs | By criterion key (`record_keys`) (A4) |
| Carried queries from an earlier run (`previous_carried`) | The project's latest run | The previous execution of the same investigation; a child gets none; a standalone brief is its own investigation (since 13 December 2026) |
| Parent extraction | All project passages | Excludes documents retrieved by this programme's child runs (§3) |

Kept project-wide on purpose:
- **Search and URL deduplication,** so no repeats.
- **Exact replay of an identical model request** (`Repository.reusable`): its identity includes project, role, model, prompt, schema, policy and the full request (A10).

---

## 5. Investigation identity

```text
canonical_key = sha256(json({
  "kind": "investigation", "role": "programme" | "child",
  "parent": <programme task id> | null,
  "question": <normalised question>,
  "criteria": sorted(criterion_key for each criterion),
  "jurisdiction": <jurisdiction or null>,
  "languages": sorted(required_languages)
}))
```

**Properties:**
- **Material scope is part of the identity:** jurisdiction, languages, role and parent. Two programmes that differ only in jurisdiction are different investigations.
- **Limits, mode and permissions are not part of it.** Continuing with more money or writing a report only are new executions of the same investigation.
- **No collisions** with criterion tasks (`sha256("criterion:" + text)`) or between roles and parents, because the hashed payloads differ in structure (A8). The existing unique constraint on `(project_id, canonical_key)` holds one record per identity.

**Known limitation:** criterion knowledge is keyed by criterion text only (existing behaviour). Two investigations with the same criterion text in different jurisdictions share criterion knowledge; the assessor sees the brief's jurisdiction. This revision doesn't change that.

### 5.1 Associating historical runs (no rewriting, no repeated research)

A programme brief may list `adopt` entries:
- `brief_file`: the original brief;
- `run_id`;
- `as`: `programme` or `child`.

**On first open:**
- Each adopted run must be finished, in the same project, with a fingerprint equal to that brief's fingerprint (the existing follow-up check).
- `as: programme` records the run on the programme task as an earlier execution.
- `as: child` creates (or finds) the child task with the adopted brief's identity, records the run as its execution, and gives it **no authorisation**, so it is never rerun automatically.
- **Only the new task rows are written.** Historical runs, claims and reports are untouched.

**Knowledge reuse needs no adoption:** criterion knowledge is shared by key, and reintegration from an adopted child runs on the next programme execution like any other child.

---

## 6. Lifecycle and accounting

### 6.1 Programme execution

1. **Open (one transaction):**
   - Find or create the programme task by canonical key.
   - Refuse with `ConfigError` unless the task is `pending` or `failed`, or new. Use `investigation reopen|approve|…` first otherwise.
   - Create the run with `settings.investigation_task`; move the task to `running`; record adoptions.
2. **Recover a child in progress** if the run is `waiting` (§6.3).
3. **Rounds** (the existing loop):
   - process retained work, acquire and follow links, over the active view;
   - reintegrate;
   - assess, over the full brief;
   - investigate: run each eligible child once (§6.2).
4. **Stop** on the existing stop reasons, plus `CHILDREN_PROPOSED` (§7). The parent doesn't stop with `NO_USEFUL_ACTION` while an eligible child that fits remains, or while reintegration work remains.
5. **Report** (§8). Then the run is `completed` and the task returns to `pending`, or `blocked` with `blocked_reason=proposal` when proposals await approval. Its coverage and `ready_to_close` are recorded.

### 6.2 Child admission and allocation

**Allocation:**
```text
research_remaining = max_usd × (1 − report_reserve) − programme_spend − open_exposure
A = min(authorised_usd, research_remaining / 1.15)        # 15 % kept for reintegration
```
Time is treated the same way. The child is not started if `A` is under $0.05, or if any derived count ceiling would be below the minimum a run needs. It then stays eligible, and is reported as work left.

**Derived child limits:**
- `max_usd = A`.
- **Time:** the same rule as money.
- **Model dispatches:** at most the parent's research dispatches left (`max_model_dispatches − report_dispatches − used`) minus 4 kept for reintegration. The parent's **report dispatch allowance is never lent.**
- **Searches and fetches:** what the parent has left.
- **Rounds, per-round settings, link depth and report reserve:** the parent's, unless the child specification sets lower values.

**Runs per execution:** each eligible child runs at most once per programme execution, and children run one at a time.

### 6.3 Durable transitions (each step is one transaction, written before anything is dispatched)

| Step | Writes | Crash after this step → resume of the parent run does |
|---|---|---|
| T1 admit | Parent: `current_child = {task, run_id (new uuid), fingerprint, brief record, allocation, authorisation}`, status `waiting`, active seconds saved, clock stopped. Child task: `running`, authorisation consumed by that `run_id`, attempt count +1 | Open the child run T2 with the saved brief, re-derived and checked against the saved fingerprint |
| T2 open child | Child run created with `settings.programme_run`, `investigation_task` | Resume the child run by its id (existing resume, interrupted charges) |
| Child research and report | Child run `completed` with its outcome | T3 |
| T3 close | Child task back to `pending` with execution record and coverage; parent `current_child` cleared, appended to `children_done`, status `running`, clock restarted | Continue: reintegration is a row-derived queue |

**Guards:**
- **Only the authorised child may run while a programme waits.** Opening any **new** run in a project with a `waiting` run is refused (`ConfigError`), unless it is exactly that programme's `current_child` (same run id and fingerprint).
- **No silent supersession:** an unrelated run never supersedes a waiting programme; the person resumes it or cancels it explicitly. `run cancel` accepts `waiting` runs; cancelling a waiting programme also cancels its open child run, charging interrupted dispatches at their bounds.
- **Resuming the child run directly is allowed.** The parent completes T3 when it is next resumed.

### 6.4 Authorisations

- **Each child execution needs one unconsumed authorisation** `{usd, source, at}`. It is consumed at T1 by recording the child run id.
- **Sources:**
  - a static child's `max_usd` in the programme brief (once, when its task is first created);
  - `investigation approve <task> --usd` for a proposal;
  - `investigation authorise <task> --usd` for any later execution.
- **Continuing a programme with more resources** means running its brief again with higher limits: the person launching the run authorises the parent's own budget. Children still need their own authorisations.
- **Nothing reruns automatically:** exhausted and blocked children have no authorisation.

### 6.5 Accounting invariants

| # | Invariant | Mechanism |
|---|---|---|
| I1 | One usage row per dispatch, in the run that sent it | Existing unique constraint `(run_id, operation_key)`; a child is its own run |
| I2 | Execution spend = the sum of the run's usage rows | Existing `_totals` |
| I3 | Programme spend = parent rows + rows of runs with `settings.programme_run` = parent | A run has at most one `programme_run`. Manual follow-ups set `parent_run`, not `programme_run`, so they are never counted in another run |
| I4 | `A ≤ research_remaining / 1.15` at admission | §6.2 and `Ledger.admit(Kind.CHILD, …, Purpose.RESEARCH)` |
| I5 | A child never spends more than `A` | The child's own ledger, restored from its own rows after any crash |
| I6 | Programme spend ≤ parent `max_usd`; the report share of money, time and dispatches is never lent | I4 and I5, one child at a time, report dispatches excluded from the lendable count |
| I7 | An interrupted dispatch is charged once, to its own run | Existing `charge_interrupted` per run |
| I8 | Each active second is recorded in one run | The parent clock stops while `waiting`; admission checks parent seconds + child-run seconds |
| I9 | Counts follow the money rule | Child count ceilings ≤ the parent's remaining; parent totals include child-run rows |
| I10 | Settlement can't double-count | The parent's open exposure is in memory only; after T3 and on every resume, totals are rebuilt from rows (I3) |

---

## 7. Dynamic decomposition (P3: propose mode only)

**Proposals:** in a programme brief with `decomposition: propose` and `max_proposals > 0`, the existing assessor call uses a programme variant of its schema that adds `investigations` proposals. Each proposal has:
- a question and 1–4 criteria with `contributes_to`;
- optional `takes_over`;
- a reason citing current gaps;
- a requested amount.

The programme variant adds one paragraph to the prompt and is used only by programme briefs, so simple runs send exactly the requests they send today. There is no new agent and no extra call.

**Checks in code, all deterministic:**
1. **Need:** each criterion named in `contributes_to` or `takes_over` is partial or unanswered, not `none` for further search, and has a recorded gap.
2. **Ownership:** no `takes_over` criterion is held by another open child.
3. **Exact duplicate:** the canonical key already exists among this programme's children (any status, cancelled included).
4. **Equivalent objective, rejected only when every comparison matches:**
   - the same scope (jurisdiction, languages);
   - the same `takes_over` set;
   - the same `contributes_to` set;
   - the question words overlap ≥ 0.6;
   - **every** proposed criterion has an existing criterion with word overlap ≥ 0.6.

   Shared vocabulary alone never rejects a proposal.
5. **Limits:** the per-execution proposal limit; one child level only.

**Outcome:**
- Accepted proposals become child tasks with status `blocked`, `blocked_reason=proposal`, and the proposal record. They hold no ownership until approved.
- Rejected proposals are saved on the run with their reason and shown to the assessor next time.
- **When a round accepts at least one proposal,** the parent ends that round with `CHILDREN_PROPOSED` and writes its report, so no money goes on research the proposals would change.
- **A person** approves (`blocked` → `pending`, with an authorisation), rejects (→ `cancelled`) or defers (→ `deferred`). The next programme execution, a new run, runs the approved children.
- **Run mode** (accepted proposals run in the same execution) isn't implemented or authorised.

---

## 8. Reporting

**Detailed report** (every investigation, parent or child, and simple runs):
1. Title.
2. **Executive summary**, concise:
   - the writer's existing direct answer (at most 8 points; the cap isn't raised);
   - a coverage line ("3 of 8 criteria answered; 2 exhausted");
   - the coverage outcome.
3. **Research limitations**, kept because they matter to the reader:
   - source permissions limiting the research;
   - criteria with gaps, as a compact table (criterion, state, main gap);
   - delegated criteria and their children;
   - integrity review notes.
4. Comparison tables, then findings sections, from the existing writer.
5. Sources, with their original URLs.

**Execution dossier** (`<run>.dossier.md`, deterministic):
- stop reason;
- rounds;
- spend and charged exposure;
- dispatch, search and fetch counts;
- searches run;
- sources not used and why;
- work left;
- children run, with their allocation and spend.

**Executive summary file** (`<run>.summary.md`): the executive summary rendered alone. No extra model call.

**Living programme summary** (`programme-<task>.md`, deterministic), regenerated at the end of every programme execution and after every child execution. It lists the programme and each child with:
- lifecycle status;
- coverage;
- authorisation and spend;
- executive summary;
- links to reports and dossiers;
- open work: proposals awaiting approval, eligible children, `ready_to_close`.

Files are written by the pipeline when `Deps.artifact_dir` is set (the CLI sets it). Child files are therefore saved even though the CLI only sees the parent outcome.

---

## 9. Assumption checks (§11 of revision 2)

| # | Assumption | Result |
|---|---|---|
| A1 | Stages can run on a criteria view while the fingerprint and criterion tasks come from the full brief | **Confirmed.** Only `Repository` reads `fingerprint()`. Stages derive keys from `brief.criteria`. A `Brief` must have at least one criterion, so an empty view skips research instead of building a brief. |
| A2 | A generated child brief can be rebuilt with the same fingerprint | **Resolved by design.** Re-derive from the parent brief, specification and allocation, and compare with the saved fingerprint. No deserialiser is needed. |
| A3 | Link states can store criterion keys | **Confirmed, with a fix.** Ids collide across briefs today; new rows store keys and readers accept both. |
| A4 | The parent sees the child's searches in discovery history | **Confirmed.** History is project-wide with run attribution; intent cooling is per run; deduplication is project-wide. **Fix:** count search allocation by key, not id. |
| A5 | The verification queue can be scoped by criterion keys | **Confirmed.** A collective set is one claim in one document. The sufficiency check's project-wide unverified count is scoped the same way. |
| A6 | The executive summary fits in the existing writer output | **Confirmed.** The existing direct answer (at most 8 points) is used unchanged; no cap is raised. |
| A7 | A `waiting` status doesn't break readers | **Confirmed, with a fix.** Only CLI `run cancel/pause` and the repository read run statuses; `run cancel` must accept `waiting`. The one-active-run index already excludes it. |
| A8 | Investigation keys can't collide with criterion keys | **Confirmed.** Both are SHA-256 hex (64 characters, the column width) of differently structured payloads; no prefix is needed or possible. |
| A9 | Task transitions cover closure by a person | **Fix.** Add `pending → completed` and `blocked → completed` to `TRANSITIONS`. This is code, not schema. |
| A10 | Request replay can't carry meaning across investigations | **Confirmed.** The identity includes the full request, prompt, schema and policy. |
| A11 | Reintegration is bounded | **Confirmed.** Follow-up 1: 135 verified links on 85 passages (243,000 characters), one extractor pass. |

---

## 10. Implementation plan

| Step | Content | Est. source | Tests |
|---|---|---|---|
| **P1** | Investigation identity and adoption; lifecycle transitions; derived coverage; the `waiting` status (one migration, applied to disposable test databases only); report layout, dossier and summary files | +300 | +250 |
| **P2** | Static children: admission, T1–T3, guards, ledger child allocation, views and takeover, reintegration, queue scoping fixes | +450 | +450 |
| **P3** | Propose-mode proposals and their checks; `investigation` CLI commands; living programme summary | +250 | +250 |

**Schema:** add `waiting` to the `run_status` check constraint. No tables or columns are added.

**Preserved:**
- simple-run fingerprints and dispatch sequences;
- historical rows and reports;
- `main`, the production database and the business database (no migration).

### 10.1 Regression scenarios (fake model, search and fetch only)

**P1:**
- Simple-run fingerprints are unchanged.
- A programme task is created once.
- Different jurisdictions give different identities.
- Adoption verifies fingerprints and writes no historical row.
- Closed or blocked tasks refuse a new execution.
- Coverage derivation, including an all-delegated programme.
- Report layout: summary first, limitations kept, technical details in the dossier.

**P2:**
- Two children contributing to one parent criterion.
- Takeover blocks parent searches, links and extraction.
- Reintegration reuses one claim and leaves out one irrelevant claim, without verification, idempotently, after a partial child.
- A crash after T1, after T2, during the child, and before T3.
- An unrelated run is refused while a programme waits.
- A child allocation is exhausted.
- The report reserve and report dispatches stay protected.
- Invariants I1–I10, checked against the rows.
- No second run of a child in one execution.
- Unrelated pending links and selected links are left alone.

**P3:**
- Proposals accepted and rejected (need, ownership, exact duplicate).
- Shared vocabulary with a different scope or criteria is accepted.
- `CHILDREN_PROPOSED`, then approval, then a new execution runs only approved children.
- The programme summary contents.

---

## 11. Summary of revisions 1 and 2

- **Current architecture:**
  - `pipeline/` (7,856 lines) runs all factual research.
  - `workflow/` (3,002) and the strategic services duplicate dispatch, budgets, active time, planning, completion assessment, synthesis, context packing and resume, and haven't run live since the replacement.
  - The pipeline imports nothing strategic.
- **Approaches:**
  - **A**, the strategic controller as coordinator: keeps every duplicate on top of every programme.
  - **B**, consolidate first: a long rewrite.
  - **C**, chosen: reaches the same end state by adding about 1,000 lines and later deleting about 7,000.
- **Retirement (separate approval):**
  - **Remove:** graph scheduling, strategic dispatch (`Engine.operation`, `operation_exposure`), reservation budgets (`budgets`, reservation parts of `accounting`), `ActiveRunClock`, Director planning (`strategy`, `planning_context`), strategic assessment and synthesis, strategic reviews, `workflow/investigation.py` and `Scope` (now unused by programmes), and the unused prompts. About 7,000 source and 3,000 test lines, plus LangGraph.
  - **Keep:** project documentation, exports and historical records.

---

## 12. As built (P1–P3, offline only)

Commits: `a4eb96e` (P1), `56e47d4` (P2), `6e3cbcd` (P3). Validated with simulated model, search and fetch only; nothing here is evidence of live model behaviour.

**Code:**
- `pipeline/investigations.py`: identity, records, lifecycle, adoption, release and cancellation, proposals, a person's actions.
- `pipeline/programme.py`: views and takeover, eligibility, allocation, T1–T3, recovery, reintegration, proposal checks, programme summary.
- Changes to existing modules: brief and brief file, loop, repository (waiting runs, guards, programme totals), ledger (child exposure, paused clock), stage (scope), corpus, knowledge, discovery and follow (scoping by criterion key), assess (context and proposal schema), write (report, summary, dossier), CLI (`investigation` group; cancel of waiting runs).
- One migration (`5b1e7c2d9a40`): `waiting` run status. Applied to `research_test` only.

**Invariants as implemented:**

| # | How it holds |
|---|---|
| I1 | A child is its own run; usage rows stay unique per run and operation |
| I2–I3 | `Repository._totals` sums the run's rows plus rows of runs whose `settings.programme_run` names it, and those runs' active seconds |
| I4 | `programme.allocate`: `min(authorised, research_remaining / 1.15)`; admitted as `Kind.CHILD` exposure on the programme ledger |
| I5 | The child's own ledger, from its own `Limits` |
| I6 | Child dispatches ≤ research dispatches left − 4; the report reserve and report dispatches are never part of an allocation |
| I7 | `charge_interrupted` per run; a waiting programme has nothing in flight |
| I8 | The programme clock is paused from T1 to T3; admission counts its own seconds plus its children's |
| I9 | Child search and fetch ceilings ≤ the programme's remaining counts; totals include child rows |
| I10 | Exposure is in memory; after T3 and on every resume totals are rebuilt from rows (`Ledger.absorb`, `Ledger.reopen`) |

**Lifecycle as implemented:** automation moves tasks only `pending` ↔ `running`, `running` → `failed` (a cancelled or failed child run), `running` → `blocked (proposal)`, and creates proposals as `blocked`. A cancelled execution releases its task to `pending` (executions are no longer superseded). Everything else is a person's action through `research-engine investigation …`.

**Behaviour to know:**
- Children run after their programme's round is saved, at most once per execution, one at a time. Children admitted in the last round are reintegrated, but no further assessment runs before the report, so those criteria appear as stale.
- A round that answers every criterion doesn't start remaining children; they stay authorised and are listed in the dossier.
- A programme's outcome counts and spend include its child runs.
- Child limits: the programme's per-round settings, depth and reserve fraction; report dispatches `min(programme's, max(2, allocated ÷ 4))`. A child isn't started below $0.05, 60 seconds, 10 dispatches, or with no search or fetch left.
- Equivalence uses word-set overlap (words of three or more letters, threshold 0.6) only after scope, takeover and contribution sets already match.
- Proposals accepted in the same reply are created in one transaction; their order among children isn't meaningful.

**Not done:** run mode for proposals; more than one child level; parallel children; live validation; migration of the business or production databases.

**Size:** source +2,178 / −107 lines across the three steps (P1 +716, P2 +893, P3 +569), about twice the §10 estimate; tests +1,278.

### 12.1 Corrections after P1–P3 (offline, before live validation)

- **Final assessment** (`ec71338`): when a child of the execution changed the programme's evidence after its last assessment, the existing assessor assesses all criteria once more before the report, within the research allowance, with no discovery. If it cannot be admitted, overall coverage is reported as stale. Recorded with the research-ended state, so a resume keeps it.
- **Incremental reintegration** (`ec71338`): claims a child verified on passages already extracted for the programme criterion are offered through the existing reuse request. Only reuse is kept; each offer is recorded per passage and criterion, so it is made once.
- **Reuse by original fact** (`14ba368`): offers follow `reused_from` to each claim's original. A copy is never offered to a criterion its original, or another copy of it, already serves, and each original is offered once. Found by a dry run on a disposable copy of real data, where about a fifth of the offers were such copies.
- **Adopted coverage** (`dc7fb37`): an adopted child's coverage is derived from its newest stored assessment, so the assessor and the programme summary don't see a finished child as unassessed.

**Observed, then changed in §12.2:** an execution dossier's "Searches" section lists the project's discovery history, including earlier runs' searches, even when the execution itself made none.

### 12.2 Corrections after the first live programme execution (offline)

The first live programme execution (retained-only, propose mode) made no proposal, and its report had no direct answer. Corrected:

- **Execution context for the assessor.** Programme requests carry `execution`: the mode, `available_actions`, `unavailable_actions` with the reason, searches and fetches left in full mode, and, in propose mode, proposals permitted, accepted and remaining. Children carry a label (`I1`, …), a `state` (`running`, `authorised`, `awaiting_authorisation[_after_failure]`, `proposal_awaiting_decision`, `deferred`, `blocked`, `ran_in_this_execution`, `closed`) and the criteria they take over and contribute to. All children are shown, not only open ones. The prompt separates what the execution can do from the value of further research. Built deterministically in `programme.refresh`; simple investigations and children get no `execution` block.
- **Decomposition record.** The programme reply may also suggest continuing an existing child (`continuations`, by label) and must say in `proposal_note` why it proposed nothing while material gaps remain. Each propose-mode assessment's outcome is recorded on the execution (`settings.decomposition`): proposals made and accepted, continuations, the note, and how many criteria were unanswered. A suggested continuation is noted on the child; it authorises nothing. Refused proposals carry their run and round. The dossier has a "Decomposition" section and says when the assessor gave no reason. Proposals are never forced.
- **One assessment per propose-mode execution.** Decomposition is decided in assessment, so a propose-mode programme execution assesses once even when the evidence hasn't changed since an earlier execution's assessment. Otherwise a retained-only continuation would stop without any assessor call. It's bounded to once per execution, after which the usual "nothing changed" rule applies.
- **Bounded summary consolidation.** When every part's statements don't fit one writer request, the sections stay as the parts wrote them. The same consolidation call then writes only the direct answer and comparison tables, from statements chosen one criterion at a time (those with most documents behind them first) while the whole request fits. The request is marked `scope: summary` and carries each statement's criteria, and the writer is told never to state absence from a selection. Every detailed finding is kept. No new agent or call type is added.
- **Explicit degradation.** Every report records how it was synthesised (`Report.notes`, rendered as "Report synthesis" lines in the dossier): one call, full consolidation, summary consolidation with counts and sizes, or degradation with its reason (a part written as cited evidence, a failed consolidation, no direct answer). An executive summary without a direct answer says so and why. It's never just the coverage line.
- **Artifacts.** The dossier lists only the execution's own searches, with a count of other executions' distinct searches. The programme summary names only report, summary and dossier files that exist, and shows suggested continuations and each execution's note on why it proposed nothing.

**Still open:** sections of a report written in parts are consolidated only when all statements fit one request. Summary selection prefers statements with more documents behind them, which approximates importance. The part writer's `already_stated` margin assumes statements of about 400 characters, so very long statements can make later parts exceed the writer's limit; these are now recorded rather than silent.
