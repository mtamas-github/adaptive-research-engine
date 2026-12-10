# Phase 5 evaluation rubrics

Written by the reviewer before the live runs. For evaluating the final reports only:
never an input to the engine (briefs, prompts, configuration or fixtures).

## Approved run configuration

| Parameter | Approved |
|---|---|
| M3 run | at most $2 |
| Financing run | at most $2 |
| Total | at most $4 |
| Planner, extractor, assessor | `luna_low` |
| Verifier, writer | `terra_medium` |
| Manual intervention | none during execution |

## 1. Crop yields and drought

- [ ] Identify the official KSH historical wheat and maize yield datasets, including product identifiers and original links.
- [ ] Distinguish harvested area, production volume and yield, including their measurement units.
- [ ] Establish actual historical coverage and latest available observations at national level.
- [ ] Identify county-level or regional datasets for both crops, including geographical definitions and historical coverage.
- [ ] Identify relevant HungaroMet historical meteorological datasets, including observation types, station coverage and available periods.
- [ ] Identify relevant Copernicus drought indicators, including their definitions, spatial resolution, frequency and historical availability.
- [ ] Establish a defensible potential historical overlap between crop and environmental datasets.
- [ ] Explain geographical and temporal alignment requirements, methodological changes and genuine limitations.
- [ ] Produce a coherent, consolidated report with traceable original evidence and no unsupported causal conclusions.

Reference points:

| Known reference | Expected discovery |
|---|---|
| KSH mez0018 | National crop yield statistics |
| KSH mez0071 and mez0072 | Territorial wheat and maize statistics |
| HungaroMet homogenised station series | Observations from 1901 to the previous year, ten stations (per the earlier description) |
| Copernicus Combined Drought Indicator | Operational from 2012, about 5 km resolution |
| Potential comparison period | From 2012, subject to actual overlap |
| Methodological limitations | Territorial definitions, measurement differences, aggregation, crop-season alignment |

## 2. Agricultural financing

Score each item as satisfied, partial, missing or permission-blocked. Evaluate operational
success, substantive success and reporting quality independently. Permission limits explain
incomplete findings but are not substantive success; an honest no-evidence report shows only
graceful failure handling.

Substantive:

- [ ] Identify multiple actual financing providers and named agricultural financing products.
- [ ] Distinguish commercial banks, public financing institutions, programme operators, guarantors and subsidy administrators.
- [ ] Identify working capital and seasonal agricultural financing products.
- [ ] Identify machinery, equipment and leasing products.
- [ ] Identify land acquisition and agricultural investment financing products.
- [ ] Establish documented financing amounts, interest rates, fees and maturities where available.
- [ ] Establish collateral, guarantees and repayment conditions.
- [ ] Establish applicant eligibility, restrictions and application requirements.
- [ ] Distinguish commercial lending, subsidised lending and public guarantee programmes.
- [ ] Establish publication dates, effective dates and current application availability.
- [ ] Distinguish advertised financing terms from actual approvals and disbursements.

Reporting:

- [ ] A coherent product-by-product comparison.
- [ ] Hungarian product names and original source links preserved.
- [ ] Material factual statements supported by verified evidence.
- [ ] Current, historical and unconfirmed product conditions distinguished.
- [ ] Missing information and source-permission limitations explicitly identified.
- [ ] No duplicated findings, inconsistent conclusions or internal reference-label leakage.
- [ ] No commercial feasibility assessments, investment recommendations or conclusions about the proposed business model.

Operational:

- [ ] Completes without manual intervention.
- [ ] Discovery in Hungarian and English.
- [ ] Respects source permissions and resource limits.
- [ ] Persists the research outcome and produces a useful report.
- [ ] Reconciles all provider dispatches and expenditure.
- [ ] Accurate and actionable terminal stop reason.

## Results

**Review outcome (independent review, 4 December 2026):** the replacement controller is
accepted operationally. Substantive research acceptance and reporting acceptance are
incomplete for both runs and are not recorded as passed. Outstanding research-effectiveness
problems:

1. Discovery concentrated on subjects already researched instead of unresolved criteria and
   permitted alternative publishers.
2. Verification accepted supported but materially irrelevant or outdated material (for
   example the Chad tied-aid credit agreement and an agricultural degree curriculum in the
   financing run).
3. The writer omitted material conditions already in verified evidence (for example the
   31 December 2026 contract deadline for dairy-processing loans).

### M3 attempt 4 (run `0bbcac80`, $0.81)

| Checklist item | Result |
|---|---|
| KSH wheat and maize datasets with identifiers and links | Partial: 4.1.21, 4.1.15, 6.4.1.8 with links; mez0018/0071/0072 not found |
| Area, production and yield distinguished, with units | Met |
| National coverage and latest observations | Partial: 1990–2020 displayed; latest not established |
| County or regional datasets for both crops | Partial: 2023 county-level wheat and maize yields from KSH's 2023 crop-results publication (wheat combines Pest county and Budapest) and the regional maize table 6.4.1.8; no historical county or regional series for wheat |
| HungaroMet historical meteorological datasets | Not met: odp.met.hu never reached |
| Copernicus drought indicators | Not met: no Copernicus source |
| Defensible historical overlap | Partial: built on KSH's PAI-based drought area, not on Copernicus |
| Alignment requirements and limitations | Mostly met: 2018 territorial change, units, PAI reference period |
| Coherent, traceable report with no causal claims | Partial: no causal claims, but internal labels leak and one overlap figure is inconsistent |

### M3 attempt 5 (run `81f50a7a`, $0.675971 of $2; preliminary, for the reviewer)

Code `a4863d8`: research-quality corrections and Phase 6 cleanup. Fresh project `89ce902f`. Unchanged question, criteria, reviewed permissions, model profiles and execution limits.

| Checklist item | Result |
|---|---|
| KSH wheat and maize datasets with identifiers and links | Mostly met: mez0018 (19.1.1.18, yields), mez0015 (production), mez0012 (harvested area) and mez0071 (19.1.2.4, wheat by county) retained and cited; mez0072 (19.1.2.5, maize by county) named but not retained |
| Area, production and yield distinguished, with units | Partial: distinguished; tonnes for production; the yield unit is not established |
| National coverage and latest observations | Not met: table fragments show 1990–1999 and rows to 2025, but the report could not bind them to a table |
| County or regional datasets for both crops | Partial: 19.1.2.4 and 19.1.2.5 identified, with the 2018 classification and the 2020 land-use assignment change; coverage not established |
| HungaroMet historical meteorological datasets | Partial: odp.met.hu observation directory reached (10-minute to monthly station data, national daily averages, station metadata); no homogenised series, periods or station coverage |
| Copernicus drought indicators | Met: CDI definition and classes, ~5 km, 10-day updates, operational from 2012, version history, WCS access and its No-Data-as-zero warning |
| Defensible historical overlap | Partial: from 2012, explicitly qualified as a proposed alignment pending crop-table years |
| Alignment requirements and limitations | Met: territorial breaks, raster-to-territory aggregation, generic crop masks, CDI versions, table symbols |
| Coherent, traceable report with no causal claims | Mostly met: organised by product, cited, qualified, no causal claims, no label leaks. Source titles from KSH pages lose their Hungarian accented letters ("szntfldi nvnyek") |

Operational: stopped at `resource_limit` after 4 rounds. The binding limit was model dispatches (52 for research of 60; 40 were extraction), not USD. 101 dispatches settled and reconciled exactly. Left pending: 15 passages (14 from one KSH Statistical Review PDF) and 107 unverified links (90 from one JRC drought-situation page).

Continuation (5 December 2026): assessed offline and not executed; no spend. The KSH table metadata is in the retained text, but it is split from the data across passages and judged without document identity. Retained-only mode cannot re-examine those settled passages, and its backlog is immaterial. See `reports/m3-attempt5-continuation-assessment.md` and `defects/ksh-character-encoding.md`.

### M3 attempt 5, consolidated (continuation run `b7431e72`, $0.355733; preliminary, for the reviewer)

**Setup:**
- Retained-only continuation on project `89ce902f` after the context, structure and encoding corrections (`583d891`, `b8b2655`).
- The five KSH table pages were re-retrieved first, at $0.
- Investigation total: $1.031704 of $2.

| Checklist item | Result |
|---|---|
| KSH wheat and maize datasets with identifiers and links | Mostly met: 19.1.1.12, 19.1.1.15, 19.1.1.18, 19.1.2.4, 4.1.21 cited; 19.1.2.5 (maize by county) listed only |
| Area, production and yield distinguished, with units | Mostly met: yield kg/hectare, production tonnes, county area hectares; national harvested-area unit not verified |
| National coverage and latest observations | Partial: yield 1990–2026, production 2018–2026 displayed; geographical level not stated |
| County or regional datasets for both crops | Partial: wheat by county established (measures, units, 2000–2026); maize listed only |
| HungaroMet historical meteorological datasets | Partial: unchanged |
| Copernicus drought indicators | Met |
| Defensible historical overlap | Partial: county-year wheat against CDI from 2012, qualified; maize unverified |
| Alignment requirements and limitations | Met |
| Coherent, traceable report with no causal claims | Partial: accent-stripped source titles persist in the source list, one uncorrected contradiction, duplicated STADAT sections, stale criterion notes |

**Operational:**
- Stopped at `no_useful_action` after 1 round, with nothing left pending. This stop reason is accurate.
- 24 dispatches, all reconciled.
- Attempt 5 history unchanged. Production database unchanged.

**Detail:** see `reports/m3-attempt5-consolidated-dossier.md` and `reports/m3-attempt5-consolidated-report.md`.

### Isolated validation of the research-quality corrections (run `edeee43a`, $0.281979 of $0.50; preliminary, for the reviewer)

Validation project `84227b9d` with 8 copied M3 source versions, retained-only; not a full M3 attempt. Details in `reports/m3-validation-dossier.md`; report in `reports/m3-validation-report.md`.

| Item | Score | Notes |
|---|---|---|
| KSH datasets with identifiers and links | Mostly met | 19.1.1.12, .15, .18, 19.1.2.4 cited with links; 19.1.2.5 listed only; 4.1.21 verified but uncited |
| Area, production, yield with units | Met | Thousand hectares, tonnes, kg/hectare nationally; hectares, tonnes, kg/hectare by county |
| National coverage and latest observations | Partial | Yield and area to 2025; production rows only to 2017; geographical level not established |
| County or regional data, both crops | Partial | Wheat established; maize listing only (needs link-following) |
| HungaroMet datasets | Partial | Directory only (needs link-following) |
| Copernicus drought indicators | Met | |
| Defensible historical overlap | Mostly met | Candidate 2012–2025 with explicit conditions; maize qualified |
| Alignment requirements and limitations | Met | |
| Coherent, traceable report, no causal claims | Mostly met | Direct answer, comparison table, coherent sections, decoded titles |

Capabilities: collective verification partly validated (one claim verified collectively; oversized sets untested live); assessment selection validated; single-call synthesis validated, multi-part consolidation untested live; source titles validated.

**Independent review (10 December 2026):** accepted.
- Validated: document and table context (for the tested material), assessment evidence selection, single-call synthesis, source-title handling.
- Partially validated: collective verification.
- Untested live: multi-part consolidation.
- The full M3 investigation is **not** passed.
- Exhaustive reproduction of verified claims in the report is not required; material coverage is what counts.
- Outstanding: extractor claim-structure breaches (`defects/extractor-claim-structure.md`).
- Next priority: permission-aware link-following (`capabilities/link-following-design.md`, for review).

### Financing (run `1d29522a`, $0.734984)

Report: `reports/financing-report.md`. Dossier with reconciliation, coverage, execution history and evidence inventory: `reports/financing-dossier.md`.

**Substantive: not met** (largely permission-blocked, plus one matching defect)

| Item | Score | Basis |
|---|---|---|
| Multiple providers and named products | Partial / permission-blocked | MFB Agrár Forgóeszköz Hitelprogram 2025, MFB Élelmiszeripari Forgóeszköz Hitelprogram 2025, Agrár Széchenyi Kártya measures (named in legislation). MFB, KAVOSZ, AVHGA, OTP, MBH, Raiffeisen, Erste and UniCredit pages were all refused |
| Distinguish banks, public institutions, operators, guarantors, subsidy administrators | Partial | Interest subsidy, grant, state guarantee and tied aid distinguished; institutions' roles not classified |
| Working capital and seasonal products | Partial | MFB working-capital programmes and their interest support; drought and frost loan subsidies listed |
| Machinery, equipment and leasing | Partial | Leasing-fee support under 114/2008. (IX. 5.) FVM rendelet listed; no product terms |
| Land acquisition and investment | Partial / permission-blocked | Investment support (up to HUF 250 million) and the historical 2001 scheme; no land-purchase product (MFB NHP Földhitel and MBH termőföldvásárlási hitel refused) |
| Amounts, rates, fees, maturities | Partial | Subsidy percentages, HUF 1 million per animal, HUF 250 million cap; no interest rates or fees. The 20-year term belongs to an Eximbank tied-aid credit and does not establish financing available to Hungarian agricultural borrowers |
| Collateral, guarantees, repayment | Partial | 2020 crisis guarantee (up to 90%, six years); no-fee state guarantee under the 2001 decree; no collateral terms |
| Eligibility, restrictions, application requirements | Partial | Dairy-animal basis, TEÁOR’25 10.51, 25% own funds, loan-commitment certificate (historical) |
| Commercial vs subsidised vs guarantee | Partial | Distinguished as mechanisms; no commercial product established |
| Publication, effective dates, current availability | Partial | Decree identifiers and dates; current availability not established |
| Advertised terms vs actual approvals and disbursements | Missing | Not addressed except the historical disbursement condition |

**Reporting: partial**

| Item | Score | Basis |
|---|---|---|
| Product-by-product comparison | Missing | A list of findings, not a comparison |
| Hungarian names and original links | Partial | Hungarian names appear in the criteria; findings translate them; sources are issue-level Magyar Közlöny links with weak titles |
| Statements supported by verified evidence | Satisfied | Every finding cited; 0 statements rejected |
| Current, historical and unconfirmed distinguished | Partial | The 2001 scheme is marked historical; the 2020 guarantee is not; current status of the 2025 programmes is unestablished but not flagged per product |
| Missing information and permission limits explicit | Partial | Missing terms stated; permission limits appear only in "Sources not used", with the same reason for every refusal |
| No duplicates, inconsistencies or label leakage | Partial | No duplicates. Criterion 6 leaks the labels ("the supplied references identify only evidence labels"). The criteria cite Eximbank tied aid, 50% concessionality and a 20-year term that the findings omit; that material is irrelevant to Hungarian agricultural borrowers in any case |
| No feasibility or recommendations | Satisfied | None |

**Operational: met, with one weakness**

| Item | Score | Basis |
|---|---|---|
| No manual intervention | Satisfied | One unattended run |
| Discovery in Hungarian and English | Satisfied | 15 Hungarian and 9 English searches |
| Respects permissions and limits | Satisfied | $0.73 of $2, 4 rounds, 24 searches; no refused page fetched. Over-restrictive because of the `www.` defect |
| Outcome persisted, useful report | Satisfied | Partial narrative persisted and delivered |
| Dispatches and expenditure reconciled | Satisfied | 80 dispatches, 80 settled; ledger $0.734984 equals usage rows; $0 unknown |
| Accurate, actionable stop reason | Partial | `max_rounds` is accurate, but the report does not say that most candidate sources were refused by policy, which was the binding limit |


## Link-following validation (run 9c297df4, project b29a829a), preliminary

$0.241915 of the $0.50 cap; stopped on `max_rounds`; M3 investigation total $1.555598 of $2. Details in [link-validation-dossier.md](reports/link-validation-dossier.md).

| Item | Score |
|---|---|
| KSH datasets with identifiers and links | Mostly met |
| Area, production and yield units | Mostly met |
| National coverage and latest observations | Partial |
| County or regional data for both crops | Partial (maize-by-county selected, not fetched) |
| HungaroMet | Partial |
| Copernicus drought indicator | Not met (factsheet not in this project) |
| Historical overlap | Partial |
| Alignment requirements and limitations | Mostly met |
| Coherent, traceable report | Met |

Link-following: recording, offers, request packing and selection validated; retrieval validated for 3 links; depth-2 traversal untested; maize-by-county destination inconclusive; selected-link fetch order defect found. Pending independent review.
