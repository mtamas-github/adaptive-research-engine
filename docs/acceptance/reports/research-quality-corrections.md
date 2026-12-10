# Research-quality corrections after the M3 consolidated review

**Date:** 10 December 2026.
**Scope:** offline only. No paid calls, no external retrieval and no permission or limit changes were made. The M3 project and the production database are unchanged: project spend is still $1.031704 over 136 usage rows, and the attempt 5 history hashes match.

## Diagnosis

### 1. Every passage had to establish the whole claim alone

**Mechanism:**
- The extractor may cite several passages for one claim. Each citation becomes its own evidence link.
- The verifier received each link as an isolated passage, and the prompt required that passage to "establish every element of the claim".
- A claim needing several passages (a table whose rows run across passages, or a first and a latest year in different passages) was therefore rejected link by link.

**Scale in M3:**
- 48 claims cite more than one passage; 45 of those cite passages of one document only.
- 23 of the 48 have no verified link.
- In the consolidated run, 39 of the 72 KSH links were rejected. The main cause was whole-table claims, for example the 19.1.1.12 harvested-area claim for 1990–2025, rejected separately on passages 4740:7044, 7044:9411 and 9411:9961.

### 2. The assessment said "missing" for facts already verified

The cause is incomplete evidence selection. It is not stale state, model reasoning or rendering.

**Request:**
- The assessor got one request covering all six criteria, with 35 items. That is about 25,000 characters of a 60,000-character limit.
- Selection took at most 12 supporting items per criterion: the oldest link of each document first, then the next oldest.

**Effect in M3:**
- 218 admissible items were verified, but the request held 35.
- None of the 11 items stating the specific units and resolution reached the assessor: kg/hectare, tonnes, hectares, about 5 km.
- The assessor's gaps were therefore correct for what it saw.

**Rendering:** the report's criteria notes are those gaps, printed as stored. The persisted assessment matches the response.

### 3. The report appended three independent narratives

**How the evidence was split:**
- The evidence (218 verified items) did not fit one writer request, so it was split by criterion and written in three dispatches.
- Each dispatch saw only the last 30 statements already made. Their sections were concatenated.

**What went wrong:**
- **Dispatch 1** had the c1 evidence and no Copernicus items. It concluded "the supplied evidence does not identify an original drought-indicator dataset".
- **Dispatch 2** had the Copernicus evidence and wrote that its evidence "corrects the earlier broad statement". Both statements stayed in the report.
- **Dispatch 3** wrote a second "STADAT" section.

No step combined the parts.

### 4. Damaged search titles in the source list

- **Source list:** the writer took each source's title from whichever cited evidence came last for that URL.
- **Evidence title:** the decoded title of its own document version, else the source's search-provider title.
- **Result:** evidence on attempt 5's versions (no decoded title) brought the stripped search title even when a re-retrieved version of the same source had the decoded one.

### 5. Discovery does not follow links found in retained documents

Discovery uses search hits and the brief's `known_urls` only. The HTML reader keeps text and structure but drops `href`s.

- **Maize by county (19.1.2.5, mez0072):** never appeared in any of the 24 searches. Its title appears in 13 retained KSH passages, as a related-table link whose URL was not kept.
- **HungaroMet:** the `odp.met.hu` observation directory was retained. Its subdirectories (`daily/`, `meta/`, `monthly/`, …) are links, and nothing follows them.
  - The data files are mostly archives, which the reviewed permissions say are not newly supported.
  - The directory was decoded before the encoding correction, so its text shows replacement characters.

**Conclusion:** the existing pipeline cannot prioritise these links. This is a missing capability, not a defect in existing behaviour, so it is not implemented here.

## Implementation

### 1. Collective verification (`pipeline/verify.py`, `agents/evidence.py`, verifier and extractor prompts)

**Evidence sets:**
- A claim's supporting links on one document version form an evidence set (S1, …), at most `MAX_SET` = 6 passages, in passage order.
- Sets never span documents or stances.
- A set too large to send is verified link by link.

**Verdicts:**
- Each link's verdict classifies its passage: `independent`, `collective`, `partial`, `contradicts` or `insufficient`.
- The set verdict says whether the passages together establish the claim, and which links are needed.

**When a link is verified:**
- It is verified when its passage establishes the claim alone, or when it is a needed link of a supported set.
- A needed link that fails or goes unanswered withdraws its set-mates' collective support (`set_incomplete`).
- The verdict records `support_basis`, and for sets the members, needed links, passage ids and set verdict.

**What is preserved:** each evidence row keeps its own passage, excerpt, document version and hash. Nothing is concatenated.

**Admissibility (`pipeline/knowledge.py`):** a collectively verified link is admissible only while every link its set needed is admissible.

**Extractor rule:** a claim may cite several passages of one document when each states a needed part. Combining documents stays forbidden.

**Unchanged:** verdicts made before evidence sets (no `support`) keep their meaning.

### 2. Assessment selection (`pipeline/assess.py`, assessor prompt)

- **Grouping:** criteria are still grouped by the same minimum (all opposing evidence plus 12 supporting items).
- **Filling:** each request is then filled with more of every criterion's ranked evidence, round-robin, up to the assessor context. Room is left for the discovery summary, at most a quarter of the limit.
- **Ranking:** documents round-robin, newest first within a document.
- **Omitted counts:** each criterion carries `omitted`, the verified items not shown. The prompt asks for gaps worded as "not established by the supplied evidence" when items were omitted.
- **Loops:** no extra assessment loop and no extra dispatch while the criteria fit one request.

### 3. Report consolidation (`pipeline/write.py`, `agents/answers.py`, `pipeline/schemas.py`, writer prompt)

**When everything fits one request:** the existing writer also returns a direct answer and comparison tables, each row citing evidence.

**When it does not fit:**
- Parts are packed in source order (host, then path), so a subject stays in one part.
- Parts are told they are partial: no answer, no tables, no general absence conclusions.
- One more writer call (same role, same prompt; no new agent) consolidates the parts' statements by label into an answer, merged sections, tables and dropped statements.

**Binding rules in code:**
- Items naming unknown statements are dropped.
- A merged item cites the union of its statements' evidence and keeps their qualifications unless it states its own.
- A drop counts only if its replacing statements are kept.
- Contradictory statements are never dropped.
- Any statement not kept and not validly dropped is reinstated under its original section.

**Fallbacks:** if the consolidation request is too large or the call fails, the parts are kept as written, as before.

**Rendering:** `## Answer`, then the comparison tables, then `## Findings`.

### 4. Source titles (`pipeline/knowledge.py`, `pipeline/write.py`)

- **Evidence title:** the title read from its own version; else the latest title read from another admissible version of the same source; else the search title. The item keeps its own `document_id`.
- **Source list:** uses the first cited title per URL, replaced only if it shows decoding damage and a later one does not.
- **On M3:** old-version evidence for 19.1.1.12, 19.1.1.15, 19.1.1.18 and 19.1.2.4 now shows the accented titles. mez0073 (19.1.2.6) keeps its stripped title, because no version of it was ever read with the decoder.

### 5. Discovery

Not implemented: diagnosis only (above).

## Regression results

`make check`:
- ruff and mypy: clean (77 source files).
- pytest: 279 passed, 4 skipped. The skips are the live test and three opt-in M3 checks.

The opt-in M3 checks were run read-only against `research_live_test` and all passed (3 passed).

New tests in `tests/pipeline/test_research_quality.py`:

| Requirement | Test |
|---|---|
| Sets are bounded, per claim and version, in passage order; other documents and opposing links are never combined | `test_a_claims_links_on_one_version_form_a_bounded_set` |
| Independent, collective, partial, contradiction and insufficient support | `test_support_classes_decide_the_link` |
| Collective support needs every needed link | `test_collective_support_needs_every_needed_link` |
| A generic (municipal budget) whole-table claim verified collectively. Each row keeps its passage, excerpt and hash. A later withdrawn needed link withdraws its set-mates from admissible evidence | `test_a_whole_table_claim_is_verified_collectively` |
| Rejection when the support is genuinely absent (a claim to 2030 on a table ending in 2025) | `test_a_claim_beyond_what_its_passages_hold_is_rejected` |
| The assessor request is filled to its budget; newest-first ranking; omitted counts | `test_assessment_fills_the_request_instead_of_a_fixed_cap`, `test_assessment_request_says_how_much_evidence_was_left_out` |
| Consolidation: merge, superseded drop, contradiction kept, unaccounted statement reinstated, unknown reference rejected, table bound, no duplicate sections | `test_consolidation_merges_drops_superseded_and_reinstates_the_rest` |
| A split report is consolidated into one, with the earlier absence conclusion removed | `test_a_split_report_is_consolidated_into_one` |
| Damaged titles never replace decoded ones | `test_a_damaged_title_never_replaces_a_decoded_one` |
| Old-version evidence takes the decoded title and keeps its own version | `test_old_version_evidence_takes_the_decoded_title_but_keeps_its_version` |
| **M3 (opt-in):** the rejected whole-series KSH claims regroup into sets | `test_retained_m3_whole_series_claims_become_evidence_sets` |
| **M3 (opt-in):** all 11 specific findings reach the assessor within its budget, and KSH titles are accented | `test_retained_m3_assessment_sees_the_specific_findings` |

**M3 assessor selection, reconstructed offline** (same evidence, 60,000-character limit):

| | Before | After |
|---|---|---|
| Items in the request | 35 | 148 |
| Size of the request | about 25,000 characters | 56,194 of 56,307 characters available |
| Specific findings included | 0 of 11 | 11 of 11 |
| c1 evidence shown | n/a | 75 of 75 |
| c3 evidence shown | n/a | 142 of 205 |

The scripted model fakes follow the prompt rules mechanically. These results show the plumbing works; they are not evidence of how a live model will verify, assess or consolidate.

**One existing check was narrowed.** `test_retained_m3_passages_get_metadata_but_no_invented_context` now selects attempt 5's KSH versions only. It was written before validation step 2 added the structured re-retrievals to the project.

## Proposed targeted validation (remaining budget $0.968296)

**Why a plain retained-only run is not enough.** Retained-only mode cannot re-examine passages that are already extracted or links already judged, and validation step 2's versions are identical under the current code, so re-fetching creates nothing new. On project `89ce902f` a retained-only run would therefore exercise only the writer: the evidence set is unchanged, so the assessor is not re-run.

**Option A: report only, on the existing project.**
- One retained-only run, same brief.
- Validates consolidation, the direct answer, tables and source titles against the current verified evidence.
- Estimate $0.06–0.10 (writer parts plus one consolidation call), with no extraction or verification.
- Does not validate collective verification or the assessment.

**Option B: targeted, in a separate validation project (recommended).**

Setup:
- Seed a new project with already-retained M3 URLs, at no model cost: the five KSH tables, the CDI factsheet, the EDO drought-situation page and the `odp.met.hu` directory.
- This needs a small script change: `scripts/reretain_known.py` currently accepts only URLs the target project holds. It would accept URLs held by a named source project instead.

Run:
- One retained-only run, ceiling $0.50.
- It exercises extraction with multi-passage citations, collective verification, the filled assessment and report consolidation. No search, under the unchanged permissions, models and limits.
- Estimate $0.35–0.50, mostly verification.

Results would be compared against the consolidated M3 report on:
- KSH table units and periods verified;
- criteria notes consistent with findings;
- one coherent report with an answer and comparison table;
- accented source titles.

Option B is not a restart of M3. M3's project, history and reports stay as they are, and the validation project is reported separately.

**Not covered by either option:** maize by county and HungaroMet variables. Both need link follow-through or new retrieval, which this approval excludes.
