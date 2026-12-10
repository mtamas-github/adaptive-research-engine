# Discovery outcomes, allocation, cooling and continuation

Status: implemented offline. Only simulated providers have been used, so it is not yet validated against a live model. No migration was needed: everything is stored in existing JSON columns.

## Why

The first open-web business investigation spent 22 of its 40 searches on reworded `site:` searches against four publishers. Whole channel categories stayed unexplored. The offline diagnosis found five causes:

- A page that returned HTTP 200 but had no readable text (built by script) was recorded as retained. Its URL could then never be fetched again.
- The assessor's discovery summary showed only the provider's hit count for each search. It did not say that the open-web default was active, and it left out fetch failures and empty pages.
- The assessor's instructions, written for allowlist-only projects, told it to search reviewed publishers by `site:`.
- Search selection always served the lowest-numbered criteria first. A query serving several criteria counted only for its lowest-numbered one.
- Nothing responded to repeated failures from one site.

## What changed

### 1. Readable content (`pipeline/retain.py`, `Corpus.retained_urls`)

- **No readable text:** a permitted page with no readable text at all is not retained. Its outcome is `failed` (non-recoverable, reason "no readable text …") and it is recorded as a `source_unreadable` event.
- **No length minimum:** short readable text is retained.
- **Retained URLs:** `retained_urls()` counts only versions with at least one passage, kept or withheld. A historical empty version stays in the history and no longer blocks a later fetch.
- **Four cases kept apart:**

  | Case | How it appears in the summary |
  |---|---|
  | Empty | `unreadable` |
  | Short readable | `short_documents`, under 300 characters |
  | Readable but irrelevant | `documents_without_evidence` |
  | Withheld by permissions | `withheld_passages` |

### 2. Outcome records and summary (`pipeline/outcomes.py`, `Knowledge.discovery`)

- **Sources:** outcomes are read from records the pipeline already keeps: search and fetch dispatches and their receipts, document versions, verified evidence (through each piece of evidence's passage), and assessments.
- **Two new events:**
  - `search_outcome`: what each search's hits became (already known, refused, chosen);
  - `source_unreadable`.
- **Attribution:** a document version records the search that fetched it (`discovered_via: {kind: search, search: <identity>}`; known URLs record `{kind: known}`). A later search returning the same URL counts it as `already_known`, never as found.
- **Fetch classification:**
  - `access` (401/403/407/451)
  - `not_found` (404/410)
  - `rate_limited` (429)
  - `transient` (408/425/5xx and transport errors)
  - `unreadable`
  - `robots`
  - `other`
- **Summary contents:**
  - `open_web` and `source_scope`;
  - `reviewed_publishers` (renamed from `permitted_publishers`);
  - every search, with criteria, results, new readable documents, already known, refused, failed, unreadable and evidence;
  - sites, with their outcomes and any cooling;
  - refused hosts.
- **Older searches:** searches recorded before criterion ids were stored get them from the planner and assessor proposals with the same text. For all 40 earlier business searches this recovered every criterion id. Their per-search outcome is marked `"not recorded"`.
- **Context pressure:** the summary is shrunk by `outcomes.fit`, never dropped. Earlier runs' searches go first, then the oldest of this run's (the newest ten stay), then the least active sites (cooling sites stay), then the reviewed-publisher list, and what was left out is counted. It never takes more than a quarter of the assessor context, so evidence keeps the rest.

### 3. Assessor and planner instructions (`prompts/assessor.txt`, `prompts/planner.txt`)

- **Open web (`open_web: true`):** prefer broad unrestricted searches that name the kind of opportunity, mechanism, audience or document a gap needs. Use `site:` or a named search only to reach a specific known source.
- **Allowlist (`open_web: false`):** the earlier rule is kept, under the name "reviewed publisher".
- **Both:** adapt to outcomes, never reword a search that found nothing new, and never propose `site:` for a site marked cooling.

### 4. Search allocation (`discovery.order_queries`, `unattempted`)

- **Order of choice:** queries are chosen one at a time for the most open criterion, by:
  1. fewest picks in this round, so every criterion with a proposal gets one before any gets a second;
  2. state, so unanswered comes before partial, which comes before answered;
  3. searches already spent on the criterion across the project;
  4. position.
- **Several criteria:** a pick counts for every criterion it serves. A query is placed by its most open criterion, not its lowest-numbered.
- **Rotation:** when a round has fewer slots than open criteria, the slots move to the least-searched criteria.
- **Need still decides:** there is no equal-shares rule. The proposals, which the assessor makes only for unanswered criteria, decide what is searched.
- **Near-duplicate guard:** a round sends at most one `site:` search per site.
- **History:** search dispatches now store `criterion_ids`. Historical records are unchanged.

### 5. Cooling (`outcomes.cooling`, `failed_urls`)

- **Within one run:** a URL is not fetched again after a non-recoverable failure (access, not found, unreadable, robots, other), nor after two recoverable ones (transient, rate limited).
- **When a site cools:**
  - after 2 access refusals, unreadable pages, not-found pages or rate limits in the run, with nothing readable from it in that run (transient errors never cool a site);
  - after 2 `site:` searches in the run that added no readable document.
- **Effects:** its `site:` searches are not sent, its search hits go after the others, and links to it go last in the pending queue. They stay pending.
- **Duration:** cooling lasts 3 rounds after the last unproductive outcome, then lapses (one probe is allowed). A later run starts clear, but every earlier outcome stays visible in the summary.
- **Never overrides access rules:** cooling only reorders and skips discovery. It never permits anything.
- **Open web only:** with the open-web default, no site takes more than half of one selection's document slots, and its other hits stay available to later rounds. Allowlist projects keep the earlier behaviour.

### 6. Continuation planner (`plan.continuation`, `Repository.previous_carried`)

- **When it applies:** when the project already has an assessment.
- **What the planner gets:** each criterion's state, what is established (300 characters) and up to 3 gaps; pending work (selected links, unextracted passages, unverified evidence); and the discovery summary.
- **Bound:** 14,000 characters, and never more than the room the planner's context leaves. It is omitted if there is no room.
- **Carried proposals:** a continuation run also keeps the previous run's last proposed searches. Searches already sent are dropped as usual.

## Tests (offline, simulated providers)

New file: `tests/pipeline/test_discovery_outcomes.py` (14 tests).

**Pure rules:**
- classification;
- multi-criterion placement;
- rotation across rounds;
- need over equal shares;
- cooling: access refusals cool only in that run and lapse; transient errors never cool; readable documents prevent cooling; unproductive `site:` searches cool the approach;
- the run's failed URLs;
- the summary is shrunk, not dropped.

**Recorded runs:**
- an empty page is not retained, not refetched in the run, and is reported;
- a historical empty version no longer blocks;
- a document is credited to the search that fetched it;
- the summary survives assessor context pressure (9,000 characters) with evidence kept.

**Integrated scenario:** open web, 4 criteria, 2 searches a round, 4 rounds, then a continuation run. One site refuses everything; one page is script-only.

- The site was searched twice in run 1 (the planner's search and one probe after its cooling lapsed). 6 of its pages were fetched, none twice.
- All 4 criteria were searched.
- The empty page was fetched once and reported.
- The last assessor request shows the site's 6 access refusals and its cooling.
- The continuation planner received all criteria, the gaps, the earlier searches and the site's history, with the cooling no longer active.
- The previous run's last proposals were searched in the continuation.
- The continuation stayed within its room.

**Full suite:** 345 passed, 4 skipped; ruff, format and mypy clean.

## Limitations

- Script-rendered pages remain unavailable (no browser). They are now reported, not counted as retained.
- Historical searches carry no per-search outcome. Their criteria are recovered from the proposals only when the text matches exactly.
- Cooling is per host. A large site with both refusing and useful sections cools as a whole, temporarily.
- A probe is allowed whenever a cooling lapses, and a new run retries a site that refused in an earlier run once before it cools again.
- Proposals carried from a previous run were made under the previous instructions. They are used only in the first round, after the planner's queries.
- The prompts and allocation are tested only with scripted models. Whether a live assessor follows the open-web rule is still to be seen.
