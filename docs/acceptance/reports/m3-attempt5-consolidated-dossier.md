# M3 attempt 5: consolidated continuation dossier

**Scope.** This dossier covers the retained-only continuation of M3 attempt 5 (validation step 3), approved on 10 December 2026, and assesses the consolidated report it produced.

**Files.**
- The original attempt 5 report and dossier (`m3-attempt5-report.md`, `m3-attempt5-dossier.md`) are preserved unchanged.
- The consolidated engine report is `m3-attempt5-consolidated-report.md`, a verbatim copy of `projects/pipeline/b7431e72-e335-4595-8146-db9b21cbef55.md`.

**Status.** The coverage scores below are our evaluation against the acceptance checklist, which stays outside the engine's inputs. They are preliminary, pending independent review.

## Run

| Item | Value |
|---|---|
| Run | `b7431e72-e335-4595-8146-db9b21cbef55` |
| Project | `89ce902f-1a43-452d-9697-2f4627027108` (same project as attempt 5) |
| Brief | `config/acceptance/m3-continuation.yaml`. Identical to `m3.yaml` except `mode: retained_only` and `max_usd: 0.5`. The question, criteria, reviewed permissions, model profiles and other limits are unchanged. |
| Code | `4cc1fa9` (context, structure and encoding corrections: `583d891`, `b8b2655`) |
| Duration | 7m55s active (08:27:45–08:35:40 UTC) |
| Stop | `no_useful_action` after 1 round: nothing left to extract or verify, and searching is disabled in this mode. This stop reason is accurate. |
| Searches / fetches | 0 / 0 |
| Work done | 49 passages extracted (34 from the re-retrieved KSH versions, 15 from the attempt 5 backlog). 179 links verified (72 new KSH, 107 attempt 5 backlog). 113 verified in total. Nothing left pending. |
| Report | `partial_narrative`, 0 rejected statements, 16 sources |

## Financial reconciliation

| Role | Dispatches | Input tokens | Output tokens | Cost (USD) |
|---|---|---|---|---|
| Extractor (`luna_low`) | 11 | 77,532 | 15,626 | 0.015570 |
| Verifier (`terra_medium`) | 9 | 177,224 | 20,101 | 0.277729 |
| Assessor (`luna_low`) | 1 | 6,199 | 2,372 | 0.001806 |
| Writer (`terra_medium`) | 3 | 24,738 | 7,178 | 0.060628 |
| **Continuation total** | **24** | 285,693 | 45,277 | **0.355733** |

- **Reconciliation:**
  - All 24 dispatches completed, and each has one usage row of kind `reported`.
  - There was no unknown-usage charge.
  - The ledger total equals the sum of the usage rows.
- **Against the approval:** $0.355733 of the approved $0.50 maximum. This is inside my estimate of $0.35–0.45. As estimated, most of it (78%) went on verification.
- **Validation step 2:** three retention-only runs (`90541fcd`, `6fb4b8c7`, `c9abc671`). Together they made 11 fetches, recorded 11 usage rows at $0, and made no model calls.

**Investigation total (project `89ce902f`):**

| Run | Spend (USD) |
|---|---|
| Attempt 5 (`81f50a7a`) | 0.675971 |
| Validation step 2 (three runs) | 0 |
| Continuation (`b7431e72`) | 0.355733 |
| **Total** | **1.031704** of the $2 investigation budget (136 usage rows) |

## History and integrity

- **Unchanged records:** the 22 documents, 21 sources and 181 claims from attempt 5 are unchanged (same hashes). The 54 new claims belong to this run.
- **Settled evidence:** the 152 attempt 5 evidence rows that were settled before this run were not updated.
- **Records this run updated, as intended:** only the 107 links and 15 passages that attempt 5 left pending. The links received verdicts, and the passages received their extraction marks; their text and hashes are unchanged.
- **Passage text:** every passage's text still matches its stored content hash (0 mismatches).
- **Quarantined versions:** the six validation versions superseded by later structure versions are quarantined. None of them has evidence.
- **Production database (`research`):** unchanged. It matches the counts taken before validation step 2.

## Effect of the corrections on the KSH tables

The five re-retrieved KSH versions produced 72 links: 33 verified and 39 rejected.

| Table | Verified | Rejected | Verified verdicts relying on recorded context |
|---|---|---|---|
| mez0012 (19.1.1.12, harvested area) | 7 | 4 | 0 |
| mez0015 (19.1.1.15, production) | 7 | 5 | 4 |
| mez0018 (19.1.1.18, yield) | 8 | 6 | 5 |
| mez0071 (19.1.2.4, wheat by county) | 9 | 16 | 8 |
| i_omn007a (4.1.21, 1990–2020) | 2 | 8 | 2 |

**What context made possible.** Several facts that attempt 5 could not establish are now verified, and each relies on the table heading carried into the data passage:
- 19.1.1.18 is in kg/hectare, and its wheat and maize yield series begin in 1990.
- 19.1.1.15 reports wheat and maize production in tonnes, and its displayed years run to 2026, with maize for 2026 marked unknown.
- 19.1.2.4 has three sections: harvested area in hectares, production in tonnes and yield in kg/hectare. It covers 2000–2026 for counties, regions and the country.

**Why 39 links were rejected:**
1. **Whole-series claims (the main cause).** The extractor drafted single claims covering a whole table, for example "annual harvested area 1990–2025 plus a 2026 row". It linked each such claim to every passage of the table. The verifier judges each link on its own passage, so every link was rejected with reasons such as "shows rows only for 1990–2000".
   - Context carries headings, not the content of neighbouring passages, so it cannot support a claim that needs the union of several passages.
   - This is the remaining structural gap. Claims needing several passages are offered for verification as separate single-passage links, not as one claim with all its passages.
2. **Off-scope claims.** Statements such as "these passages provide no drought indicators" were linked to crop-table passages and rejected as not established by the passage.
3. **Correctly unsupported claims.** For example, a column-heading claim was linked to the page header passage, which does not show the columns.

## Coverage assessment against the M3 checklist

| Checklist item | Attempt 5 | Consolidated |
|---|---|---|
| KSH wheat and maize datasets with identifiers and links | Mostly met | **Mostly met.** 19.1.1.12, 19.1.1.15, 19.1.1.18, 19.1.2.4 and 4.1.21 are cited with links. 19.1.2.5 (maize by county) is listed but its contents were never retained. |
| Area, production and yield distinguished, with units | Partial (yield unit not established) | **Mostly met.** Yield is kg/hectare (19.1.1.18, 4.1.21, 19.1.2.4) and production is tonnes (19.1.1.15). County area is hectares (19.1.2.4). The national harvested-area unit (19.1.1.12, `[ezer hektár]`, thousand hectares) was not verified: the claim drafted from it was a whole-series claim. |
| National coverage and latest observations | Not met | **Partial.** Yield is displayed for 1990–2026 and production for 2018–2026. The 2026 maize entries are marked unknown and the legend marks preliminary data. The tables' geographical level ("national") is not stated in the verified evidence, and the first year of 19.1.1.15 is not established. |
| County or regional datasets for both crops | Partial | **Partial, improved for wheat.** Wheat by county and region (19.1.2.4) is established with measures, units, 2000–2026 year columns, the 2018 classification and the 2020 land-use assignment. Maize (19.1.2.5) is still only listed. |
| HungaroMet historical meteorological datasets | Partial | **Partial, unchanged.** The observation directory is listed, but there are no variables, periods or station coverage. |
| Copernicus drought indicators | Met | **Met.** Unchanged, and supplemented by EDO reports of CDI warnings and alerts for Hungary in 2026 and the soil-moisture accuracy warning. |
| Defensible historical overlap | Partial | **Partial, improved.** The report proposes county-year wheat yield (2000–2026) against CDI from 2012. It specifies the aggregation, crosswalk and break qualifications, and keeps maize explicitly unverified. It still qualifies the overlap as unestablished. |
| Alignment requirements and limitations | Met | **Met.** Territorial classification and land-use assignment breaks, CDI versions and masks, accumulation versus reporting periods, symbol conventions across products, and the NUTS/LAU vintage. |
| Coherent, traceable report with no causal claims | Mostly met | **Partial, regressed.** See the report defects below. |

**Criteria in the engine's own assessment:**
- The engine's assessment is still 0 of 6 answered, all partial.
- Its criterion notes are partly stale and contradict the findings. For example, the c2 note says CDI spatial resolution is not established, while the findings state about 5 km.

## Report defects (consolidated report)

1. **Accent loss in source titles persists in the report.**
   - Sources 1, 5, 6 and 7 show "szntfldi nvnyek" and similar.
   - The correctly read titles are stored on the new document versions ("19.1.1.18. Fontosabb szántóföldi növények termésátlaga").
   - The writer builds its source list from the title of whichever cited evidence comes last per URL (`pipeline/write.py`, `titles = {e.url: e.title ...}`). Evidence from the attempt 5 versions still carries the search-provider title.
   - This is the encoding defect's remaining symptom, recorded under `defects/ksh-character-encoding.md`.
2. **Contradiction left in place.**
   - The meteorological section states that no original drought dataset with established applicability to Hungary was identified.
   - The CDI section then says its own evidence "corrects the earlier broad statement".
   - Both statements remain in the report.
3. **Duplicated sections.** "STADAT – arable crop tables" and "STADAT — KSH statistical tables" overlap, and the KSH scope notes are split across both.
4. **Stale criterion notes.** The c2 note and the c3 note claim details are missing that the findings establish (CDI scale and resolution, crop units).
5. **Historical 1922–1944 chart.** It is correctly labelled a secondary presentation and not an original table. It is kept as context.

No causal claims, investment recommendations or internal reference labels appear in the report.

## Conclusion

The corrections worked where they were designed to. The table titles, units and section labels now reach the extractor and the verifier, and verified yield, production and county-level units and periods are now in the report. Spend stayed within the approved amount, the earlier history is preserved and the production database is untouched.

Substantive acceptance is still incomplete:
- **National coverage** is partial: the geographical level is not stated.
- **County maize** has no data: 19.1.2.5 was never retained.
- **HungaroMet** has no variables, periods or station coverage.
- **The report** regressed on coherence (stale accented titles, one contradiction, duplicated sections).

The main remaining engine limitation is that claims needing several passages are verified one passage at a time. Closing that, or the 19.1.2.5 and HungaroMet gaps, needs either an application change or new retrieval. Neither is authorised under the current approval.
