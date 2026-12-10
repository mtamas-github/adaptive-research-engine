# Discovery intents, sufficiency, unreachable originals, challenge pages and follow-up investigations — design proposal

Status: **accepted with amendments (§8); implementation in progress in two groups.** Offline analysis only; no paid calls. Figures
come from a completed business investigation (a broad, open-web landscape run of 20
rounds and 105 searches); client details are kept outside this repository.

## 1. Outstanding research-quality issues (recorded)

| # | Issue | Evidence | Addressed by |
|---|---|---|---|
| 1 | Broad near-duplicate search intents are not recognised | 65 of 105 searches fell into 10 reworded intent groups (§2.1) | §2 |
| 2 | No recognition of diminishing returns or sufficiency for a bounded investigation | every round ended `partial`; the run always stops at `max_rounds` | §3 |
| 3 | Repeated research into an inaccessible original | 13 searches for one platform's own policy; help centre disallowed by robots.txt, policy pages script-built; 11 consecutive searches added no readable document | §4 |
| 4 | Challenge (bot-check) pages retained as readable content | a "Checking your browser…" page kept as passages (no evidence derived from it) | §5 |
| 5 | Off-topic and geographically irrelevant sources acquired and processed | 8 off-target hosts in the last 11 rounds (foreign retail, non-US services) | deferred |
| 6 | Report organisation (by source, not by mechanism) and repeated qualifications | see the run's report review | deferred |
| 7 | "201 dispatches" against a 200 model-dispatch ceiling | see below | §7 (wording fix) |

**Issue 7 clarified.** The run summary's "dispatches" counts model calls **plus**
searches (`loop.py`: `model_dispatches + searches`). The run used 96 model calls of
200 (planner 1, extractor 50, verifier 21, assessor 20, writer 4) and 105 searches
of 110. No ceiling was exceeded. Proposed fix: print the split, e.g. "201 dispatches
(96 model of 200, 105 search of 110)".

## 2. Search intents (issue 1)

### 2.1 What the data shows
Grouping the run's searches by word overlap (stop words, `site:` and years removed;
Jaccard ≥ 0.4) gives 43 groups; 10 groups of three or more hold 65 searches.
Per-search outcomes already recorded by the engine (`outcomes.py`):

| Group (generic) | Searches | New readable documents per search | Verified evidence per search |
|---|---|---|---|
| audience media kits | 15 | 0 0 1 1 0 0 1 0 1 0 0 0 0 0 1 | 0 0 0 1 0 0 1 0 2 0 0 0 0 0 0 |
| one platform's official ad policy | 13 | 1 0 0 0 0 0 0 0 0 0 0 0 1 | 2 0 0 0 0 0 0 0 0 0 0 0 1 |
| comparable companies' partnerships | 8 | 1 1 0 2 2 0 1 0 | 1 2 0 1 1 0 2 0 |
| free resource-directory listings | 7 | 1 0 0 1 0 1 1 | 1 0 0 0 0 1 3 |
| another platform's targeting rules | 5 | 1 0 0 0 1 | 1 0 0 0 2 |
| employer benefit vendors | 4 | 1 1 1 1 | 3 2 3 3 |

A new document is not enough to count as productive: in the platform-policy group,
"selected" results were mostly third-party summaries. Verified evidence is the
better signal.

### 2.2 Can the existing assessor carry intents? Yes
The assessor and planner already return `next_queries` as `PlannedQuery(text,
language, criterion_ids)`, stored with each search dispatch, and receive a discovery
summary with each earlier search's outcome. The change is small:

- **Schema:** `PlannedQuery.intent: str | None` (≤ 80 chars), a short label for what
  the search is trying to find ("publisher media kits for the purchaser audience").
  The prompt asks the model to reuse an existing label verbatim when continuing an
  intent and to coin a new one only for a different aim.
- **Persistence:** the label is stored in the search dispatch's metadata beside
  `criterion_ids`. Historical searches have none.
- **Matching (deterministic, no embeddings):** a search's intent is its declared
  label; otherwise — and also to catch a relabelled repeat — the label of the most
  similar earlier search in the project by token Jaccard ≥ 0.4 (the grouping above).
- **Summary:** a bounded `intents` list in the discovery summary: label, criteria,
  searches (this run / earlier), new readable documents, verified evidence,
  consecutive unproductive searches, state (`active`, `cooling`, `exhausted`) and
  two example queries. Under context pressure, `cooling` and `exhausted` entries are
  kept first.
- **Productivity:** a search is productive when a document it found yielded
  verified evidence; one whose documents are still unprocessed is undecided, not
  unproductive.
- **Cooling (bounded, per run):** two consecutive unproductive searches cool the
  intent for `COOL_ROUNDS` (3) rounds; one more unproductive search after it lapses
  marks it `exhausted` for the rest of the run. Selection (`unattempted`) drops
  queries matching a cooling or exhausted intent. A new run may retry each intent
  once; history stays visible.
- **Replay estimate:** on the run above this would have removed roughly 18–22
  searches (about $0.30), at the cost of up to four late verified links in the
  media-kit group. The trade-off is stated, not hidden.

## 3. Sufficiency and diminishing returns (issue 2)

**Finding:** verified links per round stayed between 3 and 15 to the last round
(6 7 11 6 3 8 12 7 15 6 5 3 4 7 14 13 7 8 5 7). A count-based stall rule would not
have stopped this run. The waste was in repeated intents, not in falling volume, so
sufficiency has to be judged against the brief's stated depth.

Proposal (assessor fields and one stop rule, no new stage):

- **Prompt:** for a bounded brief ("representative examples", "map the landscape"),
  `answered` means the stated depth is met, not exhaustive coverage.
- **Schema:** per criterion, `further_search_value: "high" | "low" | "none"` with a
  short reason. `none` requires either `answered`, or a gap stated as not publicly
  documented / original unreachable (§4).
- **Allocation:** criteria at `none` receive no new searches; `low` ranks after
  `high` in `order_queries`.
- **Stop:** new `StopReason.SUFFICIENT` when every criterion is `answered` or
  `none`, no selected links are pending, and at least one intent per criterion has
  been searched. Distinct from `ANSWERED`; reported as such.
- **Assessor input:** per criterion, rounds since its last new verified evidence and
  last new source host, and its exhausted intents.
- **Safeguards:** `max_rounds` and every resource limit remain the hard stops;
  `SUFFICIENT` cannot fire in the first two rounds.

## 4. Unreachable originals (issue 3)

- **Record:** the history already holds per-attempt outcomes (robots, unreadable,
  access). Add a project-level `unreachable_originals` summary entry: host + path
  prefix, reason, last seen, run.
- **Persistence:** robots-disallowed and unreadable (script-built) outcomes persist
  across runs as "known unreachable"; each new run may probe once (robots.txt is
  re-read anyway).
- **Assessor rule:** when the needed original is listed unreachable, state the gap
  ("original not machine-readable" / "disallowed by robots.txt"), rely on attributed
  secondary evidence already held, and propose no further searches for it. Searches
  whose hits resolve to an unreachable original count as unproductive for their
  intent (§2).
- **Report:** unreachable originals listed in the report's gaps.
- **Never** bypass robots.txt, access controls or script-only pages.

## 5. Challenge pages (issue 4) — narrow correction

In `retain.py`, after reading text (beside the zero-text check):

- A page is a challenge page when its readable text is short (≤ 1,500
  non-whitespace characters) **and** it matches a challenge marker: "checking your
  browser", "verify you are human", "are you a robot", "enable javascript and
  cookies to continue", "just a moment", "attention required", "please complete the
  security check", "press and hold", "access to this page has been denied",
  "captcha".
- **Outcome:** recorded as `source_unreadable` with reason "access challenge page",
  failed non-recoverably, classified `unreadable` (so site cooling applies). No
  attempt to pass the challenge.
- **False positives:** the length condition keeps articles that discuss CAPTCHAs.
- **Tests:** challenge variants, a long article mentioning "captcha", a short
  legitimate page.
- **Historical records:** unchanged. The existing challenge page produced no
  evidence; quarantining it would need separate approval.

## 6. Focused follow-up investigations in the same project

### 6.1 What happens today (checked in code)
A new brief with new criteria in the same project:
- **Reused project-wide:** search deduplication (`query_identity` is per project),
  retained URLs (no refetch), link records and offers, policy refusals, robots and
  discovery history.
- **Not reused:**
  - Assessments are keyed by criterion text (`criterion_key`), so no earlier
    assessment matches and the planner gets no continuation summary.
  - Every stored passage (251 here) is pending again for the new criteria
    (`extracted_for` holds criterion keys), so extraction reruns on unrelated
    documents.
  - Facts already verified under the landscape criteria are re-extracted as new
    claims and **re-verified** (duplicate verifier spend).
  - Landscape evidence is invisible to the follow-up report unless re-derived.

### 6.2 Proposal: parent criteria
A brief may name parent criteria for each new criterion (by the parent brief's
criterion text or id):

```yaml
criteria:
  - id: f1
    text: "..."
    parents: ["c4"]      # from parent_brief
parent_brief: /path/to/parent-brief.yaml
```

1. **Scoped re-extraction:** of the stored passages, only those from documents that
   supplied verified evidence for a parent criterion are extracted for the new
   criteria. Others are marked skipped for them, reason "outside follow-up scope";
   they become eligible if a later link or search reaches them.
2. **Reuse, not re-verification:** for those passages the extractor also receives
   the passage's existing verified claims (ids) and may select those that apply
   (`reused_claims`) as well as writing new ones. A reused claim keeps its verified
   links. The verifier's verdict does not depend on the criterion: it reads only the
   claim, passage, context and document metadata. New claims are verified as usual.
3. **Planner context:** the parent criteria's latest answers and gaps, bounded and
   labelled as parent background.
4. **No mixing:** the follow-up assesses and reports only its own criteria; parent
   evidence enters only through reused or new links.
5. **Spend:** the follow-up brief has its own limits; project totals stay
   cumulative.

**Without this change** a follow-up can still run today. It would pay to re-extract
every stored passage (about $0.07 here), then re-verify facts already held, and its
planner would start without landscape context.

The older strategic-task scope (`Scope` in the workflow engine) is not recommended
here: it belongs to the strategic controller, not the factual pipeline.

## 7. Size and order (if approved)
1. Challenge-page check (§5) and the dispatch wording fix: small, offline tests.
2. Intents (§2) and unreachable originals (§4): schema field, history grouping,
   summary entries, selection filter, prompt paragraphs. No migration (metadata in
   existing JSON columns).
3. Sufficiency (§3): schema field, allocation and one stop reason.
4. Parent criteria (§6): brief field, scoped extraction, extractor reuse option,
   planner context.

All offline-testable with simulated providers. Live behaviour of the assessor's
labels and sufficiency judgements needs a live check.

## 8. Accepted amendments (these override §2–§6 where they differ)

**Search intents (§2)**
- Intents have stable identifiers. The summary shows each intent's id; the assessor
  continues an intent by giving its id (or exact label), so ids survive across
  assessments and runs.
- Lexical similarity is a fallback only, for searches that carry no intent. It
  merges only when the searches also share a criterion and the same discovery
  approach (broad vs `site:` restricted to the same site). It never merges searches
  that carry different explicit intents.
- Two measures are kept apart: *evidence* (verified evidence from the documents a
  search found, for any criterion) and *progress* (verified evidence for the
  intent's own criteria). Cooling uses progress.
- Only consecutive unproductive searches count; a productive search resets the
  streak, so repeatedly productive intents are never cooled.
- Deterministic: no agents, embeddings or paid classification calls.

**Sufficiency (§3)**
- `further_search_value` and `StopReason.SUFFICIENT` approved. Demonstrated
  diminishing returns (e.g. exhausted intents) is a valid reason for `none`.
- Coverage (`answered` / `partial` / `unanswered`) and the value of continuing are
  separate fields.
- `SUFFICIENT` never fires while selected links, unextracted passages or unverified
  evidence remain.
- The report states separately which criteria are answered (scope covered) and
  which are incomplete but exhausted (no further search value).
- All existing hard limits are unchanged.

**Unreachable originals (§4)**
- Exact URL identity by default. No host or path-prefix suppression except where an
  actual applicable access rule (robots.txt, enforced at fetch time) covers it.
- Outcomes kept distinct: access restriction, robots, unreadable, missing,
  transient. Only the permanent kinds are listed as unreachable; transient failures
  stay retryable.
- Other documents on the same host, and alternative originals elsewhere, remain
  discoverable. Nothing bypasses robots.txt or access controls.

**Challenge detection (§5)**
- Implemented narrowly: a short page must match a specific challenge phrase; generic
  words alone ("captcha", "just a moment") are not enough. Positive and negative
  regression cases.

**Follow-up investigations (§6)**
- Parent criteria *prioritise* relevant existing knowledge; other stored documents
  are not permanently excluded.
- A stored document becomes eligible for new criteria without another network
  retrieval when the follow-up's own search results or links reach its URL; search
  and URL deduplication must not block that.
- Identical verified claims are reused without re-verification, keeping their exact
  evidence links, document versions, qualifications, dates and permissions.
  Relevance to the new criterion is judged separately (by the extractor selecting
  the claim for that criterion).
- Parents are resolved by stable identifiers (the parent run id and the parent
  criterion ids recorded with it, checked against the parent brief fingerprint),
  not by a file path alone.
- Each investigation keeps its own criteria, execution history, spend and report;
  project knowledge stays cumulative.

**Dispatch wording (§1, issue 7)** approved.

**Implementation groups**
- A: intents, sufficiency, unreachable originals, challenge detection, dispatch
  wording.
- B: follow-up investigations and knowledge reuse.

## 9. As built (offline; simulated providers only)

**Group A** (`2331853`)
- `pipeline/intents.py`: intent resolution, per-search outcome (productive /
  undecided / unproductive), per-run states (active / cooling / exhausted) and the
  summary's `intents` list. Lexical fallback: Jaccard ≥ 0.5, same criteria, same
  approach (broad or the same `site:`), same language. Explicit intents never merge.
- Search dispatches record `criterion_keys` and the declared `intent`.
- `unattempted`: drops queries of cooling or exhausted intents and queries whose
  criteria all have no further search value; one query per intent and language
  per round; criteria at `low` rank after `high`.
- `outcomes.unreachable`: exact URLs whose latest attempt is access, robots,
  unreadable or not-found; listed in the summary and skipped by search selection.
  Known URLs from the brief are still retried in a new run.
- `further_search_value` / `further_search_reason` on each criterion; `none` for an
  incomplete criterion without a reason counts as `low`.
- `StopReason.SUFFICIENT`: after an assessment from round 3, or whenever the run
  has nothing left to do, if every criterion is answered or at `none` and no
  selected link, unextracted passage or unverified link remains.
- Run summary: "N incomplete but exhausted" and the model/search dispatch split.
- `retain.challenge_phrase`: ≤ 1,500 readable characters and one specific
  challenge phrase.

**Group B** (`0a17a67`)
- Brief: `parent: {run_id, brief_file}` and per-criterion `parents: [ids]`; parent
  keys are criterion keys; the parent run must be finished, in the same project and
  recorded with the parent brief's fingerprint. Briefs without these fields keep
  their fingerprints (checked against the business project's two runs).
- Runs now record `criteria` (id → key) and `parent_run` in their settings.
- `Corpus.eligible_documents` / `make_eligible`: parent-evidence documents plus
  `document_eligible` events from the follow-up's search hits, selected links,
  known URLs and retrievals; no refetch.
- Extraction offers verified claims (K1, …) for eligible passages;
  `reused_claims` copies a claim and its verified links exactly (provenance gains
  `reused_from`); no verifier call for them.
- Planner `continuation.parent_findings` (bounded; shrinks first).

**Tests:** `tests/pipeline/test_research_intelligence.py` (23) and
`tests/pipeline/test_follow_up.py` (4), including two integrated scenarios. Full
suite: 376 passed, 4 skipped; ruff and mypy clean.

**Limitations**
- Rewordings with different vocabulary are only grouped when the assessor reuses
  the intent id; lexical matching is a fallback.
- A search is credited only with documents it fetched itself, not with documents
  reached later through links from them.
- Intent cooling is per run; a new run retries each intent once.
- Unreachable URLs have no expiry in search selection; a page that later becomes
  readable is only fetched again as a known URL or through a link.
- A robots-disallowed URL still takes a fetch slot the first time it is chosen.
- `SUFFICIENT` and intent labels depend on live assessor behaviour, untested.
- Resolving parents still needs the parent brief file (runs before this change
  recorded no criteria); run-id-only resolution is not implemented.
- The extractor may rewrite a claim instead of reusing it; the rewrite is then
  verified again (cost, not an error). Request-local K labels are not covered by
  the label-leak check.
- Off-topic sources and report organisation remain deferred.
