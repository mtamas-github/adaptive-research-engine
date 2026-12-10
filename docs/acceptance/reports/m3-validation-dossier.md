# Isolated validation of the research-quality corrections: results

**Run:** `edeee43a-ac5a-4d90-a361-8fa484273131`, 10 December 2026.
**Project:** validation project `84227b9d` in `research_live_test`.
**Code:** `e5b5568`.
**Brief:** `config/acceptance/m3-validation.yaml`.
**Report:** `m3-validation-report.md`, a verbatim copy of `projects/pipeline/edeee43a-….md`.

**Source scope.** The run used 8 copied M3 source versions (76 passages) under retained-only mode, so coverage scores are not comparable one-for-one with a full M3 run.

**Status of the scores.** They are our evaluation against the acceptance checklist, which stays outside the engine's inputs, and are preliminary pending independent review.

## Execution and financial reconciliation

| Item | Value |
|---|---|
| Duration | 8m03s active (10:51:10–10:59:13 UTC) |
| Stop | `no_useful_action` after 1 round: everything processed, nothing left; searching disabled. Accurate. |
| Searches / fetches | 0 / 0 |
| Work done | 71 passages extracted, 99 claims, 126 links: 87 verified, 39 rejected, 0 unverifiable, 0 pending |
| Report | `partial_narrative`, 0 rejected statements |
| Limits reached | None. 26 of 60 dispatches; 483 of 1,800 s; $0.281979 of $0.50 (research share $0.375 not reached) |

**Spend by role:**

| Role | Dispatches | Input tokens | Output tokens | Cost (USD) |
|---|---|---|---|---|
| Extractor (`luna_low`) | 17 | 103,732 | 28,071 | 0.024415 |
| Verifier (`terra_medium`) | 7 | 136,049 | 16,784 | 0.219969 |
| Assessor (`luna_low`) | 1 | 12,782 | 2,455 | 0.002506 |
| Writer (`terra_medium`) | 1 | 12,124 | 4,593 | 0.035089 |
| **Total** | **26** | 264,687 | 51,903 | **0.281979** |

- **Reconciliation:** all 26 dispatches completed, each with one usage row of kind `reported`. There was no unknown-usage charge.
- **Against the estimate:** extraction used the predicted 17 dispatches. Verification needed 7 dispatches, not the estimated 12–17, because 126 links were produced, not about 190.

**M3 investigation total:**

| Item | Spend (USD) |
|---|---|
| Earlier M3 spend | 1.031704 |
| This validation | 0.281979 |
| **Total** | **1.313683** of $2 |

**Unchanged:**
- **M3 project `89ce902f`:** byte-identical to the fingerprint taken before preparation (sources, documents, passages, claims, evidence, usage, runs, dispatches, audit events).
- **Production database:** unchanged.

## Evidence inventory

| Source (copied version) | Links | Verified | Rejected |
|---|---|---|---|
| KSH 19.1.1.12 harvested area | 11 | 6 | 5 |
| KSH 19.1.1.15 production | 13 | 4 | 9 |
| KSH 19.1.1.18 yield | 11 | 6 | 5 |
| KSH 19.1.2.4 wheat by county | 24 | 18 | 6 |
| KSH 4.1.21 (1990–) | 4 | 1 | 3 |
| CDI factsheet, JRC EDO page, `odp.met.hu` directory | 63 | 52 | 11 |

**Evidence-to-version provenance:**
- 126 of 126 links point to the copied version of their source.
- Each passage hash equals its M3 original's.
- Each excerpt equals the passage text exactly.

## 1. Collective verification

**Sets formed.** 5 evidence sets were offered: claims citing 2–5 passages of one version. None exceeded six passages.

| Set | Outcome |
|---|---|
| 19.1.2.4 wheat yield: "year columns 2000–2026; rows for counties, regions, larger regions and Budapest" (2 passages) | Set supported. Both links needed and **verified collectively**: neither passage alone shows every territorial level. |
| 19.1.2.4 production by territorial level (2 passages) | Set supported. One passage established the claim alone and was verified independently. The other, not needed, was rejected as `partial`. |
| EDO page, three repeated warning or consultation claims (2–5 passages each) | Repeated page blocks: each needed passage verified independently. One passage of a five-passage set was rejected as `partial`. |

**Comparison with the claims M3 rejected.** In M3 the extractor wrote whole-table claims, for example 19.1.1.12 "harvested area 1990–2025 plus a 2026 row". Each was linked to every passage and rejected on each one. Here the extractor instead wrote one claim per table segment, with the table's identity, unit and years:
- 19.1.1.12: 1990–2000, 2001–2022, 2026 legend, unit in thousand hectares;
- 19.1.1.18: 1990–1997, 1998–2011, 2012–2026, kg/hectare.

Most of these verified independently, using the carried table heading. The writer then stated the combined spans from the verified segments.

**So the outcome is better, but not mainly through evidence sets.** Only one claim (2 links) needed collective support.

**Oversized sets:** not exercised live (largest set: 5). Telling an oversized set apart from an unsupported claim (`unverifiable` versus `rejected`) is shown offline only (`test_an_evidence_set_beyond_the_limit_is_not_rejected_as_unsupported`).

**Rejections.** Of 39 rejected links, 38 were `partial` and 1 `contradicts`:
- **Cross-document claims (22 links).** 7 claims cited passages from several documents, mostly limitation statements such as "the supplied passages do not establish any drought indicator…". The verifier correctly judged them link by link and rejected all but 1 link. These claims break the extractor rule against combining documents.
- **Label leakage.** 4 claims put request labels in their text ("D1 is titled…", "D4 is titled…"). All were rejected because the label pointed to the wrong document.
- **Jurisdiction strictness.** The 19.1.1.15 claim "Hungarian wheat and maize production for 2018–2025" was rejected because the passage and its context do not identify the figures' coverage as Hungary. So production after 2017 is not in the report.

**Verdict: partly validated.** Evidence sets were formed, classified and judged as designed, and one claim was verified collectively. The previously rejected whole-table pattern did not recur, so the direct comparison is indirect. The oversized-set path is untested live.

## 2. Assessment

- **Coverage of the evidence.** The assessor saw all 87 verified items: 43,915 of 59,724 characters available, one dispatch. The previous fixed selection would have sent 36 items, including 9 of the 22 specific findings.
- **Units recognised:** tonnes (19.1.1.15), thousand hectares (19.1.1.12), hectares (territorial), kg/hectare (19.1.1.18).
- **Periods recognised:** 1990–2026 spans, 2000–2026 territorial columns, CDI from 2012.
- **Spatial and temporal support:** WGS84, about 5 km at the Equator, 10-day updates.
- **Other findings:** the 2018 territorial classification change, durum and spelt in wheat, CDI version changes.
- **Gaps:** consistent with the findings and worded as "not established by the supplied evidence". No gap contradicts a verified finding.
- **Not exercised live:** trimming under budget pressure, since all the evidence fitted.

**Verdict: validated** for this evidence volume.

## 3. Report synthesis

- **Path taken:** the evidence fitted one writer request, so the single-call path ran. **The multi-part consolidation path was not exercised.** That also means superseded conclusions from partial views could not arise and were not tested live.
- **Direct answer:** four statements answering the question, with yields, units, the county-level wheat table, CDI support and the candidate 2012–2025 overlap, each qualified.
- **Comparison table:** seven products. For each it gives measure and unit, geography and frequency, period and access, citations, and "not established" where the evidence is silent.
- **Sections:** one per subject (national crop tables, county wheat table, CDI, SPI/SPEI and ODP, comparability). No duplicated sections, no contradictory conclusions, no internal labels.
- **Repeated qualifications:** some limits recur in the answer, the table and the findings ("geographical level not established"). Each recurrence is attached to a different statement, which is acceptable but not condensed.
- **Genuine source contradictions:** none arose in the evidence, so this was not tested live.

**Defects:**
- Verified content from 4.1.21 (yield in kg/hectare, 1990–2020) is not cited.
- One section title repeats its gloss ("Combined Drought Indicator — combined drought indicator").
- One stray qualification ("The section label must be checked…").

**Verdict:** single-call synthesis **validated**. Consolidation, superseded-conclusion handling and contradiction preservation are **untested live** and covered offline only.

## 4. Source attribution

- **Titles:** the 5 copied KSH source rows carry M3's accent-stripped search titles ("szntfldi nvnyek"), while their versions carry the decoded titles. The report shows the decoded title for all five, and the drought and HungaroMet sources keep their own titles.
- **Provenance:** evidence-to-version attribution is unchanged (126 of 126).
- **Not tested here:** the fallback to another version's title. In this project each source has one version; that path is covered offline (`test_old_version_evidence_takes_the_decoded_title_but_keeps_its_version`) and was confirmed on M3 data.

**Verdict: validated.**

## Coverage assessment against the M3 checklist (validation scope)

| Checklist item | Consolidated M3 | Validation |
|---|---|---|
| KSH wheat and maize datasets with identifiers and links | Mostly met | **Mostly met.** 19.1.1.12, .15, .18 and 19.1.2.4 cited with links; 19.1.2.5 listed only; 4.1.21 verified but not cited |
| Area, production and yield distinguished, with units | Mostly met | **Met.** Thousand hectares, tonnes, kg/hectare nationally; hectares, tonnes, kg/hectare by county |
| National coverage and latest observations | Partial | **Partial.** Yield and area to 2025 (2026 wheat shown, maize unknown); production rows only to 2017; geographical level not established |
| County or regional datasets for both crops | Partial | **Partial.** Wheat established; maize listing only (link-following needed) |
| HungaroMet historical meteorological datasets | Partial | **Partial.** Directory only (link-following needed) |
| Copernicus drought indicators | Met | **Met** |
| Defensible historical overlap | Partial | **Mostly met.** Candidate 2012–2025, wheat county, region or country-year against aggregated CDI, with explicit conditions; maize qualified |
| Alignment requirements and limitations | Met | **Met** |
| Coherent, traceable report with no causal claims | Partial | **Mostly met.** Direct answer, comparison table, coherent sections, decoded titles; minor omissions (4.1.21) and repetition |

The engine's own assessment is 0 of 6 criteria answered, all partial, with notes consistent with the findings.

## Capability scores

| Capability | Live result | Untested live |
|---|---|---|
| Collective verification | Partly validated: sets formed and judged; 1 claim verified collectively | Oversized sets (offline only); the whole-table pattern did not recur |
| Assessment evidence selection | Validated: all findings seen, units, periods and resolution recognised | Trimming under budget pressure |
| Report synthesis | Single call validated: answer, table, sections | Multi-part consolidation, superseded conclusions, contradiction preservation (offline only) |
| Source attribution | Validated: decoded titles, provenance intact | Fallback to another version's title (offline and M3 data only) |

## Outstanding

1. **Extractor rule breaches** (new findings): 7 cross-document claims, and 4 claims quoting request labels. Both were caught by verification, but they waste verifier spend (about a fifth of links) and lose findings.
2. **Jurisdiction strictness:** a table page that never names its country cannot establish that its figures are national Hungarian figures. This blocks "national coverage" from those tables.
3. **Writer omission:** verified evidence (4.1.21) can go uncited, with no check for verified evidence omitted from the report.
4. **Consolidation path untested live.** It needs a run whose verified evidence exceeds one writer request.
5. **Link-following:** maize by county and HungaroMet variables. Recorded as a required capability (`docs/acceptance/capabilities/link-following.md`); not implemented.
