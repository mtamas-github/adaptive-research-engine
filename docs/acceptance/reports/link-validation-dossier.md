# Link-following validation: dossier

**Run:** `9c297df4-bebf-48fe-aeb8-9d9c441dd09b`, project `b29a829a`, `research_live_test`, 10 December 2026.
**Code:** `249161f`. **Brief:** `config/acceptance/m3-links.yaml` (unchanged from the preparation record).
**Outcome:** completed, stopped on `max_rounds` after 4 rounds, 384 seconds active.
**Report:** [link-validation-report.md](link-validation-report.md), copied unedited from `projects/pipeline/9c297df4-….md`.

Executed once, unattended. No code change, limit change or restart during the run. No destination URL was supplied, and the checklist was not an engine input.

## Financial reconciliation

| Role | Calls | Cost (USD) |
|---|---|---|
| Planner | 1 | 0.000338 |
| Search | 4 | 0.064000 |
| Fetch | 8 | 0 |
| Extractor | 10 | 0.012142 |
| Verifier | 6 | 0.130453 |
| Assessor | 4 | 0.011260 |
| Writer | 1 | 0.023722 |
| **Total** | **26 model calls, 34 usage rows** | **0.241915** |

- **Usage:** all rows have reported usage; nothing was charged for unknown usage.
- **Project total:** $0.241915; the preparation re-fetch was $0.
- **Cap:** $0.50; nowhere near reached.
- **M3 investigation total:** $1.313683 + $0.241915 = **$1.555598 of $2**.

## Unchanged

After the run, each of these matches its pre-run fingerprint:
- the original M3 project `89ce902f`;
- validation project `84227b9d` (99 claims, 126 evidence links, 26 usage rows, $0.281979);
- production `research` (counts, still on revision `e01a48b7c531`).

## Traversal history

| Round | Search (1 slot after round 1) | Link fetch (1 slot) | Assessor selections (in its order) |
|---|---|---|---|
| 1 | i_omn013b (KSH maize territorial table), kal17 (2017 cereals report) | none (nothing selected yet) | mez0015 production, mez0018 yield, KSH methodology, HungaroMet `daily_rain/`, HungaroMet `daily/`, KSH metadata page |
| 2 | GDO report page | KSH methodology (`mez_modsz`) | HungaroMet `meta/`, mez0040, **mez0072 (maize by county)**, mez0071 (wheat by county), GDO downloads, mez0070 |
| 3 | GDO map | HungaroMet `daily/` (depth 1) | `daily/station_meta_auto.csv` (depth 2), mez0097, mez0098, statinfo crop database, `daily/historical/` (depth 2), GDO report |
| 4 | mez0071 (wheat by county; came from search, not from the link) | HungaroMet `daily_rain/` (depth 1) | mez0071 CSV, `daily_rain/historical/` (depth 2), `daily_rain/station_meta_daily_rain.csv` (depth 2) |

**Totals:**
- 4 searches; 8 fetches: 5 from search, 3 from links.
- 21 links selected: 3 fetched, 18 left selected and unfetched, shown in the report's "Work left".
- No denials, failures or retries.
- 139 links offered but not selected.

## Important destinations

| Destination | Recorded | Offered | In the actual request | Selected | Retrieved | Verified findings |
|---|---|---|---|---|---|---|
| KSH 19.1.2.5 maize by county (`mez0072`) | Yes (from mez0012, depth 1) | Yes | Yes | Yes, round 2 | **No**: still queued at the end | None |
| HungaroMet `daily/` | Yes | Yes | Yes | Yes, round 1 | Yes, round 3 | 0 (1 claim, rejected) |
| HungaroMet `daily_rain/` | Yes | Yes | Yes | Yes, round 1 | Yes, round 4 | 0 (1 claim, rejected) |
| HungaroMet `meta/` | Yes | Yes | Yes | Yes, round 2 | No | None |
| HungaroMet depth-2 entries (`historical/`, station CSVs) | Yes (from the fetched listings) | Yes | Yes | Yes, rounds 3–4 | No | None |
| Other HungaroMet subdirectories (`10_minutes/`, `hourly/`, `monthly/` and others) | Yes | Yes | Yes | No | No | None |
| KSH methodology (`mez_modsz`) | Yes | Yes | Yes | Yes, round 1 | Yes, round 2 | 4 verified, 1 rejected |
| KSH mez0015 production, mez0018 yield | Yes | Yes | Yes | Yes, round 1 | No | None |

"In the actual request" follows from selection: the validator accepts only references the request carried.

**The two HungaroMet rejections were correct.** The extractor claimed a "separate directory for current-year data" besides `recent/`, and the listing shows no such directory.

## Why the maize table was not retrieved

1. **Configuration (mine).** `documents_per_round: 2`, chosen to limit search spend, gave links one slot per round while a search was pending. That allowed only 3 link fetches against 21 selections.
2. **Queue order (defect).**
   - **Batches:** pending links are fetched oldest selection batch first.
   - **Within a batch:** ordered by URL (`follow.pending` sorts by `updated_at, url`), not in the order the assessor listed them.
   - **Effect:** round 2 fetched the methodology page, the round-1 choice whose `http://` URL sorts first, ahead of the production and yield tables. `mez0072`, selected in round 2, was behind five remaining round-1 choices.
3. **Stopping.** The run stopped on `max_rounds`, a hard ceiling, with $0.26 unspent and 18 selections unfetched. Amendment 7 keeps such work actionable, and the report lists it, but the ceiling still ends the run.

The maize destination is therefore **inconclusive**: it shows the path up to selection, not retrieval or processing.

## Evidence inventory

| Source | Origin | Evidence links | Verified | Rejected |
|---|---|---|---|---|
| KSH 19.1.1.12 harvested area (`mez0012`) | starting page | 10 | 10 | 0 |
| KSH 19.1.2.4 wheat by county (`mez0071`) | search | 25 | 16 | 9 |
| KSH maize territorial table (`i_omn013b`) | search | 10 | 4 | 6 |
| KSH methodology | **link** | 5 | 4 | 1 |
| KSH 2017 cereals quick report | search | 4 | 4 | 0 |
| HungaroMet observation directory | starting page | 1 | 1 | 0 |
| HungaroMet `daily/` | **link** | 1 | 0 | 1 |
| HungaroMet `daily_rain/` | **link** | 1 | 0 | 1 |
| GDO map page | search | 1 | 1 | 0 |
| GDO report page | search | 0 | 0 | 0 |
| **Total** | | **58** (38 claims) | **40** | **18** |

## Assessment

All 6 criteria ended `partial`, as in every previous run. The assessor's gaps are consistent with the evidence:
- maize production and yield products not read;
- drought indicator, scale and coverage not established;
- HungaroMet variables and periods not established.

Unlike attempt 5, none of its gaps contradicts a verified finding.

## Report (summary)

**What it does well:**
- A direct answer, a comparison table and sections per source.
- Qualifications are preserved; access leads are labelled as leads.
- No causal claims.
- Correct accented titles.

**Facts it establishes:**
- **Wheat by county (19.1.2.4):** units, geography, columns 2000–2026, the 2018 territorial and 2020 county-assignment changes.
- **Maize:** only harvested area (1990–2025) and 2007–2013 territorial area.

**Weaker than the earlier validation on Copernicus:** this project never read the factsheet, so the drought indicator is only a navigation lead.

## Independent validation checklist (preliminary)

| Item | Score | Basis |
|---|---|---|
| KSH datasets with identifiers and links | Mostly met | 19.1.1.12, 19.1.2.4, 6.4.1.8 and the methodology, with links; production and yield tables only listed |
| Area, production and yield units | Mostly met | Complete for wheat; maize area only |
| National coverage and latest observations | Partial | Area to 2025 (2026 unknown for maize); wheat 2000–2026 with a national total; maize production and yield not read |
| County or regional data for both crops | Partial | Wheat met; maize only 2007–2013 area; the maize-by-county table selected but not fetched |
| HungaroMet | Partial | Directory and subdirectories listed; no variables, periods or station coverage verified |
| Copernicus drought indicator | Not met | Navigation only (met in the earlier validation from the factsheet) |
| Historical overlap | Partial | Correctly says overlap cannot yet be established |
| Alignment requirements and limitations | Mostly met | Crosswalk, aggregation and the territorial changes identified |
| Coherent, traceable report | Met | Single writer call; no contradictions or leaked labels |

## Link-following capability

| Part | Result |
|---|---|
| Recording within retained text, with context and provenance | Validated |
| Offer construction, including the two corrections | Validated |
| Packing into the actual request | Validated (all 40 carried in each round's request) |
| Assessor selection | Validated: the selections were relevant and generic (production/yield tables, county tables, metadata, station metadata, historical data) |
| Retrieval through permissions and existing limits | Validated for 3 links; no denials or failures to exercise |
| Depth-2 traversal | **Untested**: selected, never fetched |
| Processing into verified findings | Partly validated: 4 verified from the methodology page; 0 from the two listings (correct rejections) |
| Priority of selected links | **Defect**: fetch order ignores the assessor's order |
| Maize-by-county destination | **Inconclusive** |

## Outstanding

1. **Queue order defect:** corrected offline after review (see "Review outcome and correction" below).
2. **Validation coverage:** depth-2 retrieval remains untested live.
3. **Search/link denial inconsistency:** still open (recorded earlier).
4. **Multi-part consolidation:** still untested live.
5. **Budget:** $0.444402 of the $2 M3 investigation budget remains.

## Review outcome and correction

**Independent review:** accepted link recording, offer construction, context packing, autonomous selection, and the demonstrated link retrieval and evidence-processing lifecycle. Depth-2 retrieval remains untested live. Full M3 substantive acceptance remains incomplete.

**Contributing factor: restrictive configuration.** This validation used `documents_per_round: 2` to limit search spend, which left links one fetch slot per round while a search was pending. That limited retrieval to 3 of 21 selections, together with the queue-order defect. Future normal research should use the standard document allocation unless there is a specific reason to constrain it.

**Queue-order correction (offline, `pipeline/follow.py`):**
- Each selection records `[assessment, rank]` in the existing link state's provenance: the assessor's own order, within a count of the assessments that chose links. No migration.
- Queued links are offered again first, marked `queued`. Choosing one again moves it into the newest assessment's order; queued links not chosen stay queued and are not counted as unchosen offers.
- Pending links are fetched newest assessment first, then in the assessor's order. URL order is no longer used.
- A queued link retained through another path (search, a known URL) is no longer offered or counted as work left, and is settled as fetched.
- Provenance, permission decisions per frozen policy, retry attempts and every existing ceiling are unchanged.
- **Tests:** 3 new; full suite 303 passed, 4 skipped; ruff and mypy clean.
