# Run dossier — 0bbcac80-52d3-4a77-9f73-23ce06016568

Question: What official data sources provide historical wheat and maize yields and drought indicators in Hungary, and at what geographical and historical levels can these datasets be meaningfully compared?

- **c1**: Identify official original statistical products providing historical wheat and maize production and yields in Hungary. Establish publisher, product/table identifier or original link, crop/measure definitions, units, geographical levels, actual first/latest covered periods and continuity, frequency, access and update practices. Distinguish production, harvested area and yield; do not infer unseen series or require downloading every historical observation.
- **c2**: Identify official original datasets providing historical drought indicators and relevant environmental measurements applicable to Hungary. Establish publisher/product identity, what each indicator or measurement means, units or index scale, spatial support, historical coverage, frequency/reference period, access and update practices. Distinguish observations, derived indices and modelled products; record inaccessible data honestly.
- **c3**: Establish material definitions, units, geographical granularity, historical coverage, frequency, access methods, revision/update practices and methodological qualifications for the identified crop and environmental products from their original tables or metadata. State which details are established and which remain unestablished; a link to an unread dataset is only an access lead.
- **c4**: Determine the evidenced overlapping geographical and temporal coverage at which the identified crop and drought/environmental datasets can meaningfully be compared. Identify compatible units of analysis, aggregation/reference periods and any required crosswalk or harmonisation. Qualify proposed alignment when originals do not establish it. Do not calculate correlations, join unseen data or infer causal relationships.
- **c5**: Identify material differences in definitions, crop/area denominators, spatial resolution/support, temporal reference periods, frequency, methodology, revisions and source vintages that affect comparability. Distinguish directly established comparability from supported qualified inference and unresolved alignment. Do not assume that similarly named measures or shared publisher coverage are equivalent.
- **c6**: Identify genuine material data gaps and limitations relevant to the original question, distinguishing unavailable, inaccessible, withheld, unprocessed and not-yet-established information. Preserve contrary evidence and source-specific qualifications; do not claim global absence from an unsuccessful search or demand an exhaustive inventory of every product.

## Outcome

- Stop reason: `max_rounds` after 4 round(s)
- Report kind: `partial_narrative`
- Started 2026-12-04T18:05:03.906806+00:00, ended 2026-12-04T18:19:54.540652+00:00, active seconds 890.5837335842662

## Financial reconciliation

| Measure | Value |
|---|---|
| Approved ceiling | $1.45 |
| Ledger spend (reported usage) | $0.810103 |
| Ledger charged for unknown usage | $0 |
| Usage rows: reported | $0.810103 |
| Usage rows: estimated | $0 |
| Dispatches / settled | 85 / 85 |
| Reconciled | yes |

| Role | Dispatches | Cost |
|---|---|---|
| assessor | 4 | $0.006193 |
| extractor | 20 | $0.032114 |
| fetch | 24 | $0.0 |
| planner | 1 | $0.000354 |
| search | 24 | $0.384 |
| verifier | 11 | $0.359872 |
| writer | 1 | $0.02757 |

## Coverage assessment (final)

### c1 — partial

KSH/STADAT is evidenced as a source for crop statistics. Table 4.1.21 is titled as covering harvested area, total production and average yield for important field crops from 1990 onward, and a supplied table excerpt shows wheat and maize values for 1990–2020. A maize table also reports harvested area in hectares, production in tonnes and yield in kg/hectare for 2015–2019; an international maize table displays production in thousand tonnes for 2010–2019. The evidence does not establish all requested original links, definitions, geographical levels, actual latest periods, continuity, frequency or update practices for the relevant crop series.

- Gap: The original table links and full metadata or methodological definitions are not supplied.
- Gap: The wheat and maize products' complete/latest periods, continuity, frequency and update practices are not established; related links are leads, not reviewed data.
- Gap: Geographical level and crop/area definitions are not established for each series.

### c2 — partial

KSH/STADAT identifies a drought-affected-area product, table 5.6.1, titled as covering 1985 onward. It reports affected area in thousand km² and its share as a percentage; the displayed years include 1985, 1990, 1995–1999 and 2000–2025, not every intervening year. Other evidence identifies Budapest annual mean temperature and precipitation from 1901 onward, and a PAI indicator whose formula includes specified temperature and precipitation reference periods and additional factors. The available evidence does not establish complete definitions, spatial support, frequency, access/update practices or full historical coverage for these products. E21/E31's broad statement that no indicators are identified is contradicted by these specific product evidence items.

- Gap: The drought-area indicator's method, geographical support and observation/reference period are not given.
- Gap: PAI's units or index scale, spatial support, full coverage, frequency, publisher/product identity and update practices are not established; only its source attribution for displayed 2021 values and some methodological features are evidenced.
- Gap: The station weather table's measurements, stations, units, coverage and update practices are not established.
- Gap: The evidence does not establish which products are observations, derived indices or modelled products, or whether any data are inaccessible.

### c3 — partial

Some product identities, units and periods are established: crop table 4.1.21 is titled for harvested area, total production and average yield from 1990 onward; a maize excerpt distinguishes hectares, tonnes and kg/hectare; drought table 5.6.1 reports area in thousand km² and share in percent, with shown years through 2025. A displayed international maize table was last updated in 2021, and territorial classifications changed from 2018. The evidence does not establish the full requested metadata for the identified products. Related-table links do not establish the contents of unread materials.

- Gap: Crop and environmental definitions, geographical granularity and coverage endpoints are incomplete or absent for several products.
- Gap: Frequency, access methods and revision/update policies are not established apart from the cited international table update and general STADAT notation for revised/unknown values.
- Gap: The territorial classification change is documented, but product-specific application and any historical crosswalk are not established.
- Gap: The drought table's missing intervening years are not explained; no inference about missingness or underlying availability is warranted.

### c4 — partial

A limited temporal overlap is evidenced between the drought-area table's displayed years and the crop excerpt: drought-area observations are shown for 1990 and 2000–2020, while crop values are shown for 1990–2020. This is only an evidenced year-range overlap, not proof of comparable geography, reference periods or compatible units. Crop county-level maize yields are reported for 2023, but corresponding drought/environment values and a crosswalk are not established. E21/E31's claim of no established overlap is too broad for the displayed year overlap, but the evidence still does not establish meaningful dataset alignment.

- Gap: The crop table excerpt's geographical level and the drought-area series' spatial support are not established as compatible.
- Gap: No matching observations, harmonisation rules, territorial crosswalk or common aggregation/reference period are supplied.
- Gap: The years shown for each series do not establish complete annual coverage or comparable temporal definitions.

### c5 — partial

Material differences are evidenced: crop production, harvested area and yield are separate measures with different units; drought area and drought-affected share are distinct measures. The drought-area observations shown are not every intervening year. Territorial classification changed from 2018, with earlier levels differing, and the international maize table has a stated 2021 update. PAI uses April–August mean temperature and October–August weighted precipitation in its quotient and also accounts for other factors. Product-specific comparability, denominator definitions, spatial support, revisions and source-vintage alignment remain unestablished.

- Gap: No full methodological metadata establishes crop definitions, harvested-area denominators or drought-index construction.
- Gap: No product-specific territorial crosswalk or evidence that similarly named measures use equivalent definitions is supplied.
- Gap: Revision history and vintage alignment across crop and environmental products are not established.

### c6 — partial

The evidence establishes several limits: linked methodological materials are mentioned but their contents are not supplied; a drought-area table shows selected years rather than every intervening year; and some passages provide only navigation or incomplete excerpts. This supports treating those details as not established, not as proof that data are unavailable. Evidence also identifies specific crop, drought and weather products, so claims that no such products are identified are contradicted by the supplied evidence. The evidence does not classify gaps as inaccessible, withheld or unprocessed.

- Gap: No evidence establishes whether missing table years are unavailable, withheld, unprocessed or simply omitted from the excerpt.
- Gap: The contents of linked databases and metadata remain unreviewed; their existence does not establish series details.
- Gap: Access failures, data withholding and product-specific update status are not established.

## Execution history

| # | Time (UTC) | Role | Model | Status | In/out tokens | Cost | Detail |
|---|---|---|---|---|---|---|---|
| 1 | 18:05:03 | planner | gpt-6-luna | completed | 831/540 | 0.000354 |  |
| 2 | 18:05:10 | search |  | completed |  | 0.016 | site:ksh.hu STADAT búza kukorica termésátlag termésmennyiség betakarított terület idősor vármegye módszertan (hu; 10 results) |
| 3 | 18:05:12 | search |  | completed |  | 0.016 | site:aszalymonitoring.vizugy.hu Magyarország aszálymonitoring adatok állomás térkép idősor index módszertan (hu; 8 results) |
| 4 | 18:05:17 | search |  | completed |  | 0.016 | site:met.hu aszály agrometeorológiai adatok csapadék talajnedvesség történeti adatok HungaroMet (hu; 10 results) |
| 5 | 18:05:23 | search |  | completed |  | 0.016 | KSH termésátlag vármegye éves adat aszálymonitoring időbeli területi összehasonlítás módszertan (hu; 10 results) |
| 6 | 18:05:27 | search |  | completed |  | 0.016 | Hungarian Central Statistical Office STADAT wheat maize yield harvested area production county time series metadata methodology (en; 10 results) |
| 7 | 18:05:34 | search |  | completed |  | 0.016 | Hungary official drought indicator historical data drought monitoring system index spatial resolution archive methodology (en; 10 results) |
| 8 | 18:05:39 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn013c.html |
| 9 | 18:05:40 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_int052b.html |
| 10 | 18:05:41 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn001c.html |
| 11 | 18:05:41 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_files/kor/hu/kor0039.html |
| 12 | 18:05:42 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_evkozi/e_qsma003a.html |
| 13 | 18:05:43 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat?lang=hu&theme=mez |
| 14 | 18:05:44 | extractor | gpt-6-luna | completed | 7470/2065 | 0.00178 |  |
| 15 | 18:05:57 | extractor | gpt-6-luna | completed | 8188/2846 | 0.002242 |  |
| 16 | 18:06:14 | extractor | gpt-6-luna | completed | 4844/1440 | 0.001205 |  |
| 17 | 18:06:23 | verifier | gpt-6.1-terra | completed | 27913/1858 | 0.037203 |  |
| 18 | 18:06:53 | verifier | gpt-6.1-terra | completed | 13771/1678 | 0.022161 |  |
| 19 | 18:07:24 | assessor | gpt-6-luna | completed | 2885/1894 | 0.001236 |  |
| 20 | 18:07:36 | search |  | completed |  | 0.016 | KSH STADAT búza termésmennyiség termésátlag betakarított terület hosszú idősor módszertan (hu; 10 results) |
| 21 | 18:07:39 | search |  | completed |  | 0.016 | KSH STADAT kukorica búza növénytermesztés adatok metaadatok területi bontás frissítés (hu; 10 results) |
| 22 | 18:07:42 | search |  | completed |  | 0.016 | KSH STADAT 6.4.1.8 kukorica 15.1.1.39 aszály közös évek területi bontás (hu; 10 results) |
| 23 | 18:07:47 | search |  | completed |  | 0.016 | KSH kukorica aszállyal érintett terület területi osztályozás 2018 összehasonlíthatóság (hu; 10 results) |
| 24 | 18:07:52 | search |  | completed |  | 0.016 | KSH 15.1.1.39 Aszállyal érintett területek módszertan metainformációk (hu; 10 results) |
| 25 | 18:07:58 | search |  | completed |  | 0.016 | Magyarország hivatalos aszályindikátor környezeti mérési adatok adatbázis módszertan történeti adatok (hu; 10 results) |
| 26 | 18:08:03 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn002b.html |
| 27 | 18:08:03 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_szn |
| 28 | 18:08:05 | fetch |  | completed |  | 0.0 | https://ksh.hu/kiadvanyok/fenntarthato-fejlodes-indikatorai/2024/3-16 |
| 29 | 18:08:06 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn007a.html |
| 30 | 18:08:07 | fetch |  | completed |  | 0.0 | https://ksh.hu/s/kiadvanyok/fenntarthato-fejlodes-indikatorai-2022/3-16-sdg-2 |
| 31 | 18:08:07 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_files/kor/hu/kor0001.html |
| 32 | 18:08:08 | extractor | gpt-6-luna | completed | 6202/1940 | 0.001591 |  |
| 33 | 18:08:20 | extractor | gpt-6-luna | completed | 6898/2880 | 0.00213 |  |
| 34 | 18:08:37 | extractor | gpt-6-luna | completed | 6589/2079 | 0.001699 |  |
| 35 | 18:08:50 | extractor | gpt-6-luna | completed | 6518/2604 | 0.001954 |  |
| 36 | 18:09:05 | extractor | gpt-6-luna | completed | 3621/1601 | 0.001163 |  |
| 37 | 18:09:15 | verifier | gpt-6.1-terra | completed | 24569/2123 | 0.035184 |  |
| 38 | 18:09:52 | verifier | gpt-6.1-terra | completed | 25401/2372 | 0.037261 |  |
| 39 | 18:10:36 | verifier | gpt-6.1-terra | completed | 19070/1819 | 0.028165 |  |
| 40 | 18:11:09 | assessor | gpt-6-luna | completed | 3960/2219 | 0.001506 |  |
| 41 | 18:11:24 | search |  | completed |  | 0.016 | KSH STADAT búza kukorica termésátlag betakarított terület hosszú idősor módszertan mértékegység (hu; 10 results) |
| 42 | 18:11:28 | search |  | completed |  | 0.016 | KSH Tájékoztatási adatbázis növénytermesztés búza kukorica idősor területi bontás frissítés (hu; 10 results) |
| 43 | 18:11:31 | search |  | completed |  | 0.016 | KSH növénytermesztés aszállyal érintett területek területi bontás megye régió idősor (hu; 10 results) |
| 44 | 18:11:36 | search |  | completed |  | 0.016 | KSH STADAT területi osztályozás 2018 előtte utána adatok összehasonlíthatósága (hu; 10 results) |
| 45 | 18:11:41 | search |  | completed |  | 0.016 | aszállyal érintett terület éves adatok 1985 2025 módszertan területi szint (hu; 10 results) |
| 46 | 18:11:45 | search |  | completed |  | 0.016 | KSH 15.1.1.39 aszállyal érintett területek módszertan területi bontás adatok (hu; 10 results) |
| 47 | 18:11:50 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xftp/gyor/szn/szn16.html |
| 48 | 18:11:51 | fetch |  | completed |  | 0.0 | https://ksh.hu/stadat_evkozi_6_2 |
| 49 | 18:11:53 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/s/kiadvanyok/fobb-novenykulturak-termeseredmenyei-2023/index.html |
| 50 | 18:11:54 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_uw002.html |
| 51 | 18:11:54 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_evkozi_6_7 |
| 52 | 18:11:56 | fetch |  | completed |  | 0.0 | https://ksh.hu/s/kiadvanyok/fenntarthato-fejlodes-indikatorai-2022/3-16 |
| 53 | 18:11:57 | extractor | gpt-6-luna | completed | 6880/3304 | 0.00234 |  |
| 54 | 18:12:19 | extractor | gpt-6-luna | completed | 6195/2349 | 0.001794 |  |
| 55 | 18:12:34 | extractor | gpt-6-luna | completed | 6095/2543 | 0.001881 |  |
| 56 | 18:12:49 | extractor | gpt-6-luna | completed | 6109/1592 | 0.001407 |  |
| 57 | 18:13:00 | extractor | gpt-6-luna | completed | 3888/2084 | 0.001431 |  |
| 58 | 18:13:13 | verifier | gpt-6.1-terra | completed | 24733/2149 | 0.035478 |  |
| 59 | 18:13:50 | verifier | gpt-6.1-terra | completed | 22401/2494 | 0.034871 |  |
| 60 | 18:14:37 | verifier | gpt-6.1-terra | completed | 23134/2346 | 0.034864 |  |
| 61 | 18:15:19 | assessor | gpt-6-luna | completed | 4873/2537 | 0.001756 |  |
| 62 | 18:15:35 | search |  | completed |  | 0.016 | KSH STADAT búza kukorica betakarított terület összes termés termésátlag módszertan metainformációk 4.1.21 (hu; 10 results) |
| 63 | 18:15:43 | search |  | completed |  | 0.016 | KSH STADAT növénytermesztés búza kukorica hosszú idősor legfrissebb év frissítés területi bontás (hu; 10 results) |
| 64 | 18:15:48 | search |  | completed |  | 0.016 | KSH STADAT 4.1.21 crop production harvested area yield metadata frequency territorial level (en; 10 results) |
| 65 | 18:15:54 | search |  | completed |  | 0.016 | KSH STADAT 4.1.21 területi szint éves adatok búza kukorica (hu; 10 results) |
| 66 | 18:15:58 | search |  | completed |  | 0.016 | STADAT aszállyal érintett területek területi bontás éves adat referencia-időszak (hu; 10 results) |
| 67 | 18:16:01 | search |  | completed |  | 0.016 | KSH területi osztályozás 2018 területi adatok összehasonlíthatósága módszertan (hu; 10 results) |
| 68 | 18:16:04 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/eng/xstadat/xstadat_annual/i_omn007a.html |
| 69 | 18:16:05 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_hosszu/h_omf001b.html |
| 70 | 18:16:06 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/teruleti-adatok |
| 71 | 18:16:08 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_eves_6_5 |
| 72 | 18:16:10 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_annual_4_1 |
| 73 | 18:16:12 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/s/kiadvanyok/a-fontosabb-novenyek-vetesterulete-2025-junius-1 |
| 74 | 18:16:13 | extractor | gpt-6-luna | completed | 7479/2163 | 0.00183 |  |
| 75 | 18:16:26 | extractor | gpt-6-luna | completed | 6557/1379 | 0.001346 |  |
| 76 | 18:16:36 | extractor | gpt-6-luna | completed | 7037/514 | 0.000961 |  |
| 77 | 18:16:40 | extractor | gpt-6-luna | completed | 6788/1514 | 0.001436 |  |
| 78 | 18:16:50 | extractor | gpt-6-luna | completed | 4968/2291 | 0.001643 |  |
| 79 | 18:17:03 | extractor | gpt-6-luna | completed | 5858/1099 | 0.001136 |  |
| 80 | 18:17:11 | extractor | gpt-6-luna | completed | 2962/1696 | 0.001145 |  |
| 81 | 18:17:22 | verifier | gpt-6.1-terra | completed | 29224/2259 | 0.040519 |  |
| 82 | 18:17:59 | verifier | gpt-6.1-terra | completed | 22791/2413 | 0.034856 |  |
| 83 | 18:18:39 | verifier | gpt-6.1-terra | completed | 13450/1172 | 0.01931 |  |
| 84 | 18:18:58 | assessor | gpt-6-luna | completed | 4654/2459 | 0.001695 |  |
| 85 | 18:19:14 | writer | gpt-6.1-terra | completed | 15290/2456 | 0.02757 |  |

Assessments saved: round 1 at 18:07:36, round 2 at 18:11:24, round 3 at 18:15:35, round 4 at 18:19:14

## Sources refused by the source policy

| Host | Results refused |
|---|---|
| aszalymonitoring.vizugy.hu | 4 |
| www.met.hu | 4 |
| real.mtak.hu | 3 |
| gwpo-gwp.org | 2 |
| agraragazat.hu | 2 |
| miklosnemes.github.io | 1 |
| repo.aki.gov.hu | 1 |
| vizeink.hu | 1 |
| www.sciencedirect.com | 1 |
| www.interregeurope.eu | 1 |
| www.levego.hu | 1 |
| mezohir.hu | 1 |
| www.oeconomus.hu | 1 |

## Evidence inventory

Links by verification status: verified 173, rejected 72

Verified links only, grouped by source document.

### Aszállyal érintett területek – Fenntartható fejlődés indikátorai - KSH

https://ksh.hu/kiadvanyok/fenntarthato-fejlodes-indikatorai/2024/3-16

- [c2,c3; supporting] An area is drought-free where PAI<6 °C/100 milliméter.
- [c2,c3; supporting] Between 2000 and 2023, the proportion of drought-affected areas in Hungary substantially exceeded 50% on numerous occasions; the passage identifies 2000, 2003, 2007, 2012, 2013, 2015 and 2022 as exceptionally drought-stricken years.
- [c2; supporting] Drought is described as part of Hungary’s climate and as characteristic on average in four years out of every ten.
- [c3,c5; supporting] For the majority of KSH indicators of type 3, the observed trajectory is evaluated by comparing only the base-year value and the last available year; the intervening years’ trajectory is disregarded.
- [c3; supporting] For the type 3 evaluation described, percentage change is calculated as (last available value – base value) / base value * 100; the evaluation uses 3% thresholds in the desired direction and the opposite direction.
- [c2,c3; supporting] In 2021 and 2022, the proportion of areas affected by precipitation deficit in the country was 70–85%.
- [c2,c3; supporting] In 2023, the proportion of drought-affected areas nationally was 13%; the passage attributes this to abundant precipitation and says only mild or moderate drought occurred in the Dél-Alföld area.
- [c2,c3; supporting] PAI also takes into account the number of hot days, the length of the precipitation-deficient period, groundwater depth, and the changing water requirements of agricultural crops over time.
- [c2,c3,c5; supporting] PAI is the quotient of mean temperature for the April–August period and weighted precipitation total for the October–August period.
- [c3,c5; supporting] Some indicators are evaluated differently: the full time series is used for annual mean surface temperature, precipitation amount, and the number of hot and frost days.
- [c2,c3; supporting] The KSH sustainable-development indicator page identifies the National Directorate General for Water Management (Országos Vízügyi Főigazgatóság) as the source for the 2023 spatial distribution of calculated PAI values.
- [c2,c3; supporting] The STADAT table 15.1.1.39 is titled “Aszállyal érintett területek” (areas affected by drought).
- [c2,c3; supporting] The catalogue includes Budapest annual mean temperature and Budapest annual precipitation, each labelled “1901–”.
- [c2,c3; supporting] The drought-affected area indicator is determined using the Pálfai drought index (PAI).
- [c2,c3; supporting] The indicator catalogue includes “Aszállyal érintett területek” (areas affected by drought), numbered 3.16.

### Aszállyal érintett területek – Fenntartható fejlődés indikátorai - KSH

https://ksh.hu/s/kiadvanyok/fenntarthato-fejlodes-indikatorai-2022/3-16

- [c2,c3; supporting] An area is drought-free where PAI < 6°C/100 milliméter, while an area has extreme drought where PAI > 12°C/100 milliméter.
- [c2,c3; supporting] Between 2000 and 2021, the share of areas affected by drought in Hungary substantially exceeded 50% on numerous occasions; the passage identifies 2000, 2003, 2007, 2012, 2013, 2015 and 2021 as notably droughty years.
- [c2,c3,c4; supporting] In 2021, at least mild drought affected 70% of the country’s territory.
- [c2,c3; supporting] On average, drought occurs in Hungary in four years per decade.
- [c2,c3,c5; supporting] PAI is the quotient of the mean temperature for April–August and the weighted precipitation total for October–August.
- [c2,c3; supporting] The STADAT table for the indicator is identified as 15.1.1.39, “Aszállyal érintett területek” (areas affected by drought).
- [c2,c3; supporting] The area affected by drought is determined using the Pálfai drought index (PAI).
- [c2,c3,c4; supporting] The displayed 2021 PAI values are presented as a territorial distribution; the passage attributes the source to the Országos Vízügyi Főigazgatóság.
- [c2,c3; supporting] The drought-affected area share was 80% in 2013 and 87% in 2012; the passage says the 2013 drought was less severe than the 2012 drought, primarily because spring weather was much wetter than average.
- [c2,c3,c5; supporting] The index also takes into account the number of hot days, the length of precipitation-deficient periods, groundwater depth, and the changing water requirements of agricultural crops over time.
- [c2,c3; supporting] The indicator listing includes Budapest’s annual mean temperature and annual precipitation amount, each labelled “1901–”, and Budapest’s annual number of hot and frosty days, also labelled “1901–”.
- [c2,c3; supporting] The passage describes 2014 and 2016 as drought-free; in 2017 the share of areas affected by drought reached 51%.
- [c2,c3,c6; supporting] The publication’s data contain information available on 2022. október 31-én; it directs readers to the STADAT links indicated for the indicators for fresher data, where updates made after the manuscript was closed are available.
- [c2,c3; supporting] The sustainable development indicators listing includes an indicator titled “Aszállyal érintett területek” (“Drought-affected areas”).
- [c2,c3; supporting] “Aszállyal érintett területek” (“Drought-affected areas”) is listed as indicator 3.16 under Water in the Natural resources section.

### Aszállyal érintett területek – Fenntartható fejlődési célok - KSH

https://ksh.hu/s/kiadvanyok/fenntarthato-fejlodes-indikatorai-2022/3-16-sdg-2

- [c2,c3; supporting] A figure presents the geographical distribution of PAI values calculated for 2021; its source is the Országos Vízügyi Főigazgatóság. In 2021, at least mild drought affected 70% of the country’s territory.
- [c2,c3,c5; supporting] An area is drought-free where PAI < 6°C/100 milliméter; extreme drought occurs where PAI > 12°C/100 milliméter.
- [c2,c3; supporting] In 2013, the share of areas affected by drought was 80%, lower than the 87% in 2012; 2014 and 2016 were drought-free. The share was 51% in 2017, 3% in 2020, and 70% in 2021.
- [c2,c3; supporting] In Hungary, between 2000 and 2021, the share of areas affected by drought considerably exceeded 50% on numerous occasions. The passage identifies 2000, 2003, 2007, 2012, 2013, 2015 and 2021 as notably drought-affected years.
- [c2,c3,c5; supporting] The 2020 annual share of areas affected by drought was 3%, despite 2020 being described as the third most severe year for April droughts after 2007 and 1946.
- [c2,c3,c5; supporting] The PAI also takes account of the number of hot days, the length of the precipitation-deficient period, groundwater depth, and the changing water requirements of agricultural crops over time.
- [c2,c3; supporting] The STADAT table for areas affected by drought is identified as 15.1.1.39.Aszállyal érintett területek.
- [c2,c3,c5; supporting] The listed indicator “Aszállyal érintett területek” is calculated using the Pálfai drought index (PAI). The index is the ratio of the mean temperature for the április–augusztusi időszak to the weighted precipitation total for the október–augusztusi időszak.
- [c2,c3; supporting] The listed indicators include Budapest annual precipitation, 1901–; Budapest annual number of hot and frost days, 1901–; and Budapest annual mean temperature, 1901–.
- [c2,c3,c6; supporting] The listed indicators include areas affected by drought and the share of irrigated areas within agricultural land.
- [c2,c3,c6; supporting] The passage lists the indicators “Az öntözött területek mezőgazdasági területen belüli aránya” (share of irrigated areas within agricultural land) and “Biológiailag inaktív területek” (biologically inactive areas), without giving their definitions, units, coverage, or source details.
- [c2,c3,c6; supporting] The passage lists “A felszín alatti vizek nitrátszennyezettsége” (nitrate pollution of groundwater) and “A Duna biokémiai oxigénigénye” (biochemical oxygen demand of the Danube) among indicators, without specifying measurement units, spatial support, coverage, or data products.
- [c2,c3,c6; supporting] The passage lists “Aszállyal érintett területek” (drought-affected areas) among the indicators under “Az éhezés megszüntetése”; it does not provide a product identifier, publisher, data values, or methodological details for the indicator.
- [c2,c3,c6; supporting] The passage lists “Aszállyal érintett területek” (drought-affected areas) as an indicator; it does not establish a particular drought measurement or dataset.
- [c2,c3,c6; supporting] The passage lists “Az agrár-környezetgazdálkodásban részt vevő területek” (areas participating in agri-environmental management), “Ökológiai gazdálkodás” (organic farming), and “Tápanyagmérleg” (nutrient balance) among indicators, without specifying definitions, units, spatial or temporal coverage, or source details.
- [c2,c3,c6; supporting] The publication’s data contain information available on 2022. október 31; for more recent data, it directs readers to the STADAT links indicated for the indicators, where updates after the manuscript closing are available.
- [c2,c3,c6; supporting] “Aszállyal érintett területek” (drought-affected areas) is listed among indicators under the Sustainable Development Goals section headed “Az éhezés megszüntetése.” The passage provides no indicator definition, units, spatial support, historical coverage, frequency, access method, or update practice.

### STADAT – 4.1.21. Harvested area, total production and average yield of main field crops (1990–)

https://www.ksh.hu/docs/eng/xstadat/xstadat_annual/i_omn007a.html

- [c1,c3; supporting] Table 4.1.21 reports a last update of 08 February 2021 and links to methodology, meta information and the Dissemination database – Crop production; it also lists related publications and tables.
- [c1,c3; supporting] The displayed values are annual observations; the passages do not state a publication frequency or an update schedule.
- [c1,c3,c5,c6; supporting] The passages do not establish the geographical level, crop-definition details, table 4.1.21 methodology, or the meaning of its missing-value marks; they provide links to further information but not that information itself.
- [c2,c4,c6; supporting] The passages identify no drought indicators or environmental measurement datasets, and establish no temporal or geographical overlap between crop data and environmental data.

### Szántóföldi növények

https://www.ksh.hu/docs/hun/xftp/gyor/szn/szn16.html

- [c1,c3,c5; supporting] The report identifies “Betakarított terület” (harvested area), “Betakarított termésmennyiség” (harvested production) and “Termésátlag” (yield) as separate measures. Its table gives harvested area in ezer hektár, production in ezer tonna, and yield in kilogramm/hektár.
- [c1,c3; supporting] The report provides the STADAT tables address http://www.ksh.hu/stadat_szn and lists kommunikacio@ksh.hu as a contact.
- [c1,c3; supporting] The report says the next bulletin, “Szántóföldi növények, 2017,” was scheduled for publication in 2018. január.
- [c1,c3,c5; supporting] The report states in its narrative that in 2016 wheat was harvested from 1040 ezer hektár and yielded 5,6 millió tonna, with an average yield of 5380 kilogramm/hektár; it describes the area as 1,1 %-kal nagyobb than the previous year.
- [c1,c3,c5; supporting] The report states that in 2016 maize was harvested from 1023 ezer hektár, produced 8,8 millió tonna, and had an average yield of 8610 kilogramm/hektár; it describes the area as 11 %-kal smaller than the previous year, production as one-third higher, and yield as 49 %-kal higher.
- [c1,c3; supporting] The report’s table labels its crop statistics “Szántóföldi növények, 2016” and includes the crops búza and kukorica.
- [c1,c3; supporting] The report’s table presents the 2016 maize harvested area as 1 023 ezer hektár, harvested production as 8 807 ezer tonna, and yield as 8 610 kilogramm/hektár.
- [c1,c3; supporting] The report’s table presents the 2016 wheat harvested area as 1 040 ezer hektár, harvested production as 5 592 ezer tonna, and yield as 5 380 kilogramm/hektár.
- [c1,c3,c5; supporting] The table reports the previous-year and 2011–2015. évek átlaga comparisons for maize harvested area as 89,3 and 85,2; production as 132,8 and 124,2; and yield as 148,7 and 145,7, each expressed as a percentage index with the relevant comparison period equal to 100,0%.
- [c1,c3,c5; supporting] The table reports the previous-year and 2011–2015. évek átlaga comparisons for wheat harvested area as 101,1 and 98,5; production as 104,9 and 117,6; and yield as 103,9 and 119,6, each expressed as a percentage index with the relevant comparison period equal to 100,0%.

### STADAT – 7.4.4. A kukorica termésmennyisége (2000–)

https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_int052b.html

- [c1,c3; supporting] The STADAT maize production table is titled “7.4.4. A kukorica termésmennyisége (2000–)”; the displayed international table covers 2010–2019 and reports production in ezer tonna (thousand tonnes).
- [c1,c3,c5; supporting] The international maize production table states “Forrás: FAO-adatbázis” (Source: FAO database) and marks the data as “Revideált adat” (revised data).
- [c1,c3,c4; supporting] The international maize table includes a row for Magyarország (Hungary), alongside other countries and regional aggregates.
- [c3,c5; supporting] The international table reports its last update as 2021. február 25.

### STADAT – 4.1.15. A fontosabb gabonafélék termesztése és felhasználása (2015–)

https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn001c.html

- [c1,c3; supporting] STADAT table 4.1.15 is titled “A fontosabb gabonafélék termesztése és felhasználása (2015–)” and is presented as a table about cultivation and use of important cereals.
- [c1,c3,c6; supporting] STADAT table 4.1.15 lists 4.1.1. A mezőgazdaság főbb adatai as a related long time series, and lists Tájékoztatási adatbázis – Növénytermesztés as related data.
- [c1,c3,c5; supporting] The displayed STADAT table section separately identifies harvested area, total harvested production and yield; it does not make these measures interchangeable.
- [c1,c3,c5; supporting] The displayed section of STADAT table 4.1.15 is for Kukorica and contains 2015, 2016, 2017, 2018 and 2019 values for harvested area (Betakarított terület), in hektár; total harvested production (Betakarított összes termés), in tonna; and yield (Termésátlag), in kg/hektár.
- [c1,c3; supporting] The table page gives “Utolsó frissítés: 2020. október 13.”

### STADAT – 4.1.16. A fontosabb szántóföldi növények termesztése és felhasználása (2015–)

https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn002b.html

- [c1,c3,c6; supporting] KSH STADAT table 4.1.16 is titled “A fontosabb szántóföldi növények termesztése és felhasználása (2015–)” and is marked “Utolsó frissítés: 2020. október 13.”
- [c1,c3; supporting] The page identifies 4.1.21 as a related annual table titled “A fontosabb szántóföldi növények betakarított területe, összes termése és termésátlaga”.
- [c1,c3; supporting] The passage displays table 4.1.16 values for Bab for 2015, 2016, 2017, 2018, and 2019, including harvested area in hektár, total harvested production in tonna, and average yield in kg/hektár.
- [c1,c3,c6; supporting] The passage does not show wheat or maize values, geographic levels, or table methodology details.

### STADAT – 4.1.21. A fontosabb szántóföldi növények betakarított területe, összes termése és termésátlaga (1990–)

https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn007a.html

- [c1,c3,c6; supporting] A table fragment is headed “Termés, ezer tonna” and contains annual rows from 1990 through 2020; the column headings identifying the crops and geographical levels are not present in the passage.
- [c1,c3,c6; supporting] A table fragment is headed “Termésátlag, kg/hektár” and gives annual yield figures for 1990 through 2008; the crop and geographical column headings are not present.
- [c1,c3; supporting] STADAT table 4.1.21 is titled “A fontosabb szántóföldi növények betakarított területe, összes termése és termésátlaga (1990–)” (harvested area, total production and average yield of the more important field crops).
- [c1,c3,c5,c6; supporting] The passage displays the text “Vissza a Vetésterület. Előzetes adat © Központi Statisztikai Hivatal, 2011”; it does not establish that the preceding production or yield table is itself the cited preliminary sown-area product.
- [c1,c3,c5,c6; supporting] The passage includes annual production figures under “Termés, ezer tonna,” but does not identify which figures are wheat or maize or provide the missing column headings.
- [c1,c3,c4; supporting] The table includes wheat (Búza) and maize (Kukorica), with annual values shown from 1990 through 2020 in the supplied excerpt.
- [c1,c3; supporting] The table page links to methodology and metadata information and identifies a related long time series, 4.1.1. A mezőgazdaság főbb adatai, and a related Tájékoztatási adatbázis – Növénytermesztés.
- [c1,c3; supporting] The table page states “Utolsó frissítés: 2021. február 08.”

### STADAT – 6.4.1.8. A kukorica termelése (2000–)

https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn013c.html

- [c3,c4,c5; supporting] For the displayed regional classification, the table states that from 2018. január 1-jétől the territorial classification uses capital and planning-statistical region, county and planning-statistical region, and statistical large region; before that, the corresponding territorial levels were different as specified in footnotes a, b and c.
- [c1,c3,c5; supporting] The STADAT regional maize table reports its last update as 2021. február 08.
- [c1,c3,c4; supporting] The STADAT table is titled “6.4.1.8. A kukorica termelése (2000–)” and its displayed regional table covers 2014–2020.
- [c1,c3,c6; supporting] The STADAT table lists methodological and metadata information, and links to related long time series, annual tables, the Information Database – Crop Production, thematic maps and publications; the passage does not provide the contents of those linked materials.

### STADAT – 5.6.1. Aszállyal érintett területek (1985–) - KSH

https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_uw002.html

- [c2,c3; supporting] A STADAT 5.6.1. termék címe „Aszállyal érintett területek (1985–)”; a táblázat az aszállyal érintett terület nagyságát ezer km²-ben és arányát %-ban közli.
- [c2,c3,c6; supporting] A STADAT 5.6.1. táblázat forrásaként az Országos Vízügyi Főigazgatóság van megjelölve; az oldalon szereplő utolsó frissítés dátuma 2021. január 27.
- [c2,c3,c6; supporting] A közölt STADAT 5.6.1. táblázat éves adatokat sorol fel 1985-től 2020-ig; a 2020-as adat 3,1 ezer km² és 3%.

### STADAT – 3.6.15. A fontosabb növénytermesztési termékek felvásárlási átlagára

https://www.ksh.hu/docs/hun/xstadat/xstadat_evkozi/e_qsma003a.html

- [c1,c3,c5; supporting] STADAT table 3.6.15 is a table of average procurement prices for crop products, with wheat and shelled maize shown in Ft/kg; the displayed observations are monthly and begin in 2017. It is a price table, not a production or yield table.
- [c3,c6; supporting] The displayed part of the STADAT 3.6.15 price table extends through 2020, but the supplied passage ends during the 2020 monthly entries and does not establish the table’s complete latest period.
- [c1,c2,c3,c6; supporting] The footer identifies the source as “Központi Statisztikai Hivatal” and includes “© ... 2011”; the passage does not establish that the preceding figures concern wheat, maize, drought, or environmental measurements.

### STADAT – 4.1.1. A mezőgazdaság főbb adatai (1960–)

https://www.ksh.hu/docs/hun/xstadat/xstadat_hosszu/h_omf001b.html

- [c1,c3; supporting] STADAT table 4.1.1 is titled “A mezőgazdaság főbb adatai (1960–)” and reports a last update of 2020. október 19.
- [c1,c3; supporting] Table 4.1.1 links to the Tájékoztatási adatbázis – Növénytermesztés and lists related annual tables, publications and other agricultural data.
- [c2,c4,c6; supporting] The passages identify no drought indicators or environmental measurement datasets, and establish no temporal or geographical overlap between crop data and environmental data.
- [c1,c3,c6; supporting] The table 4.1.1 passages provide crop production figures, but do not provide wheat or maize harvested area or yield figures in the displayed section.

### A fontosabb növények vetésterülete, 2024. június 1. – Központi Statisztikai Hivatal

https://www.ksh.hu/s/kiadvanyok/a-fontosabb-novenyek-vetesterulete-2025-junius-1/

- [c2,c3,c6; supporting] A footnote states “Data source: HungaroMet,” but the passage does not identify the associated dataset or the measurement to which that source statement applies.
- [c3,c5,c6; supporting] An HCSO publication reports that on 2025. június 1-jén agricultural area in Hungary was about 5.0 million hectares; 82% was used as arable land and 15% as grassland.
- [c3,c6; supporting] Between 2014 and 2018, the area of fallow land expanded continuously, reaching 1.8 times the period's initial value after one year and 3.2 times that value by the end of the period.
- [c3,c6; supporting] Fallow is agricultural arable land that is part of crop rotation but is not used for crop production in a given year and is temporarily rested; it consists of uncropped black fallow and green fallow.
- [c3,c5,c6; supporting] From 2025, KSH no longer collects data on uncropped areas; reporting is partly replaced by data on rested areas not used for field crop production in the given year.
- [c3,c6; supporting] In 2023, fallow land in Hungary accounted for 2.9% of used arable land.
- [c3,c6; supporting] In 2025, the area of rested land was 216 thousand hectares.
- [c1,c3,c5; supporting] The HCSO publication says the largest area was sown with winter wheat and that sunflower was sown on a record area, approaching the area of maize; this is sowing-area information, not a reported production or yield series.
- [c2,c3,c5,c6; supporting] The HCSO publication states that in June 2025 the weather was the second warmest and driest since the beginning of the 20th century, and that nationally only one-sixth of the usual precipitation fell; it also describes uneven spatial and temporal precipitation distribution.
- [c2,c3,c4,c5,c6; supporting] The HCSO text describes soil moisture deficits, drought extending across the country with the onset of summer heatwaves, and lack of moisture especially in the central Alföld; it does not identify a drought indicator dataset, measurement units, index scale, spatial support specification, or historical series.
- [c3,c6; supporting] The KSH takes data for compiling the sown-area total from the Single Applications submitted to the Hungarian State Treasury and aligns its methodology with the concepts used in those applications.
- [c1,c3,c6; supporting] The footnote identifies STADAT 19.1.1.8, “Hungary's agricultural land by land-use categories [thousand hectares],” as a source of further data.
- [c1,c3,c5; supporting] The passage reports sown area for autumn wheat and maize in 2015, 2023, 2024 and 2025, in thousand hectares. Autumn wheat: 992.1, 1 033.3, 874.6 and 978.3, respectively. Maize: 1 164.9, 788.6, 906.8 and 770.2, respectively.
- [c1,c3,c5; supporting] The passage states that in 2025 the sown area was 978 thousand hectares for autumn wheat and 770 thousand hectares for maize; the accompanying table gives the more precise figures as 978.3 and 770.2 thousand hectares, respectively.
- [c1,c3,c5; supporting] The passage states that the regional distribution of production changed little in the last ten years. The passage does not identify the crop in that sentence.

### Főbb növénykultúrák terméseredményei, 2023

https://www.ksh.hu/s/kiadvanyok/fobb-novenykulturak-termeseredmenyei-2023/index.html

- [c1,c3; supporting] A KSH módszertani hivatkozásai között szerepel a 19.1.1.12. „Fontosabb szántóföldi növények betakarított területe”, a 19.1.1.15. „Fontosabb szántóföldi növények termésmennyisége” és a 19.1.1.18. „Fontosabb szántóföldi növények termésátlaga” című tábla.
- [c1,c3; supporting] A KSH további adatokként felsorolja a 19.1.2.5. „A kukorica termelése vármegye és régió szerint” táblát.
- [c1,c3; supporting] In 2023, 14,9 millió tonna gabona was produced; the harvested area was more than 2,4 millió hektár.
- [c1,c3,c5; supporting] In 2023, wheat production was 5,9 millió tonna, one third more than the preceding year; the harvested area was close to 1,1 millió hektár, 7,6% greater than the preceding year. Its yield was 5,6 tonnás hektáronkénti termésátlag, close to 27% above the 2022. évi level.
- [c1,c3; supporting] Magyarországon 2023-ban 6,3 millió tonna kukoricát takarítottak be; ez az unió termelésének 10%-a volt.
- [c1,c3; supporting] Magyarországon 5,9 millió tonna búzát takarítottak be 2023-ban; ez az elmúlt húsz év második legnagyobb termése, és az összes uniós termésmennyiség 4,4%-a.
- [c1,c3; supporting] Magyarországon a kukorica termésátlaga 8,2 tonna/hektár volt, ami 18%-kal haladta meg 2018–2022 átlagát.
- [c1,c3,c4,c5; supporting] Maize yields in 2023 varied by county: Borsod-Abaúj-Zemplén had the highest, 9,6 tonna hektáronként; Nógrád and Zala had 9,4 tonna per hectare; Csongrád-Csanád and Jász-Nagykun-Szolnok had the lowest, 5,8 and 5,9 tonna per hectare, respectively.
- [c1,c3; supporting] The 2023 wheat yield of 5,6 tonnás hozama was the second highest since 1921; the maize yield of 8,2 tonna hektáronkénti termésátlaga was the fourth highest.
- [c1,c3; supporting] The passage is titled “Főbb növénykultúrák terméseredményei, 2023.”
- [c2,c4,c6; supporting] The passage says that more and greater amounts of precipitation fell during the plants’ vegetation period in 2023, but local extremes occurred; prolonged hot periods did not hinder crop development. It also says that increased irrigable and irrigated areas in recent years contributed to higher yields.
- [c1,c3,c4,c5; supporting] Wheat production varied by county in 2023: the largest amounts were produced in Jász-Nagykun-Szolnok and Békés counties, accounting for 9,9 and 9,6% of the country’s production, respectively. The highest yields were in Vas (6,7 tonna), Borsod-Abaúj-Zemplén (6,4 tonna), and Nógrád (6,3 tonna) counties; the lowest were in Csongrád-Csanád (4,8 tonna/hektár), Bács-Kiskun and Békés (both 5,2 tonna/hektár). For the figure, Pest county and Budapest are combined.

### Kzponti Statisztikai Hivatal

https://www.ksh.hu/stadat?lang=hu&theme=mez

- [c1,c2,c3,c6; supporting] The KSH navigation lists agricultural censuses (“Mezőgazdasági összeírások”) and an OSAP section, but this passage does not identify a specific crop or environmental dataset, table, or coverage period.
- [c3,c4,c5; supporting] The KSH navigation lists the TSZJ territorial code system and the NUTS system, described as a nomenclature of statistical territorial units; it does not specify the geographical level of any crop or environmental data product.
- [c1,c2,c3,c6; supporting] The Központi Statisztikai Hivatal website navigation lists “Mezőgazdaság” (Agriculture), “Adatok, kiadványok” (Data, publications), “Összefoglaló táblák (STADAT)” (Summary tables), and “Tájékoztatási adatbázis” (Information database) as site topics or resources.

### Hungarian Central Statistical Office

https://www.ksh.hu/stadat_annual_4_1

- [c1,c3,c6; supporting] HCSO STADAT lists table 4.1.15, “Production and use of main cereals,” covering 2015–2019, updated 13.10.2020.
- [c1,c3,c6; supporting] HCSO STADAT lists table 4.1.16, “Production and use of main crops grown on arable land,” covering 2015–2019, updated 13.10.2020.
- [c3,c4,c5; supporting] HCSO lists TSZJ territorial codes and NUTS among its geographical classifications.
- [c1,c2,c3,c6; supporting] The Hungarian Central Statistical Office (HCSO) lists Summary tables (STADAT), a Dissemination database, methodology metainformation, concepts and definitions, and information about statistical data collections among its services and resources.
- [c1,c3,c5,c6; supporting] The passages identify official HCSO crop tables but do not establish that wheat and maize are separately reported in the cited tables, nor give crop-specific definitions, units, geographical levels, or the tables' access and revision practices.

### Összefoglaló táblák (STADAT) - Idősoros éves, területi adatok - KSH

https://www.ksh.hu/stadat_eves_6_5

- [c3,c4,c5; supporting] From the changes described, Budapest and Pest county are also planning-statistical regions, while Central Hungary is exclusively a statistical large region.
- [c3,c4,c5; supporting] The passage says that publications already present data by territorial unit for 2017 annual data and for 2018 intra-year and annual data according to the new territorial numbering system.
- [c1,c3,c6; supporting] The site lists agriculture among the STADAT table topics.
- [c2,c3,c6; supporting] The site lists annual time-series and regional data under STADAT environmental tables; the passage does not identify a specific drought indicator or measurement.
- [c3,c4,c5; supporting] The territorial numbering system changed from 2018. január 1-jétől; the passage says international and domestic legal changes motivated the transformation and that several territorial classifications were modified.

### Központi Statisztikai Hivatal

https://www.ksh.hu/stadat_evkozi_6_2

- [c3,c6; supporting] The KSH site describes its specialist statistics section as providing information about statistics under KSH responsibility, including data sources, production processes, methods, output products and their documentation.
- [c3,c6; supporting] The KSH site lists concepts and definitions as information on important concepts and nomenclatures used in published outputs and statistical production processes.
- [c1,c2,c3,c6; supporting] The KSH site navigation includes STADAT tables for agriculture, environment, and territorial data, including county-level data; the passage does not identify a particular crop or environmental table or establish its contents or coverage.
- [c1,c3; supporting] The KSH site navigation lists STADAT summary tables, a statistical information database, and yearbooks, pocketbooks and data collections among its data and publication offerings.
- [c3,c4,c5; supporting] The passage gives http://www.ksh.hu/teruleti_szamjel_menu as the location of the latest documentation for the territorial code system.
- [c3,c4,c5; supporting] The passage says that Budapest and Pest megye are also planning-statistical regions, while Közép-Magyarország is exclusively a statistical macroregion.
- [c3,c4,c5; supporting] The passage states that KSH publications report 2017 annual and 2018 intra-year and annual data by territorial unit according to the new territorial code system.

### Összefoglaló táblák (STADAT) - Évközi, területi adatok - Megyénkénti adatok

https://www.ksh.hu/stadat_evkozi_6_7

- [c3,c6; supporting] A KSH weboldalának felsorolása módszertant, metainformációkat, szakstatisztikai dokumentációkat, adatbázisokat, STADAT-összefoglaló táblákat és adat- és információigénylési lehetőséget is megnevez.
- [c3; supporting] The KSH lists methodological recommendations and guidelines supporting the statistical data-production process and its elements.
- [c3; supporting] The KSH publishes information on the concepts and nomenclatures used in its published output products and statistical data-production processes.
- [c1,c2,c3; supporting] The KSH site lists STADAT tables under Agriculture and Environment, as well as county data and other territorial data.
- [c3,c6; supporting] The listed county pages were updated on 2021.01.11.

### 15.1.1.1. Környezet, kommunális ellátás főbb adatai

https://www.ksh.hu/stadat_files/kor/hu/kor0001.html

- [c3,c5,c6; supporting] A footnote states that from 2007 the forest-symptom data are not comparable with data for earlier years because the boundaries of the damage categories changed, owing to the transition to international methodology (ICP Forests) and damage categories.
- [c2,c3,c6; supporting] The STADAT listing identifies “15.1.1.1. K�rnyezet, kommun�lis ell�t�s f�bb adatai” and provides XLSX and CSV table-list links. It states “Utolsó frissítés: 2026. október 30.”
- [c3,c5; supporting] The STADAT listing marks revised data with a green number and unknown data with “..”.
- [c2,c3; supporting] The environmental table gives the following annual water-consumption-per-capita values: 38,0 in 2000; 36,6 in 2001; 37,5 in 2002; 39,0 in 2003; 36,8 in 2004; 36,8 in 2005; 36,8 in 2006; 37,4 in 2007; 36,0 in 2008; 35,9 in 2009; 34,1 in 2010; 34,1 in 2011; 34,4 in 2012; 33,5 in 2013; 33,0 in 2014; 34,0 in 2015; 34,2 in 2016; 34,8 in 2017; 35,1 in 2018; 35,7 in 2019; 37,2 in 2020; 38,2 in 2021; 38,4 in 2022; 37,6 in 2023; 39,0 in 2024; and 39,8 in 2025.
- [c3,c6; supporting] The legend marks green numbers as revised data.
- [c2,c3; supporting] The listed STADAT tables include 15.1.1.37. Magyarország és Budapest időjárásának adatai, 15.1.1.39. Aszállyal érintett területek, and 15.1.2.12. Időjárási adatok megfigyelőállomásonként.
- [c2,c3; supporting] The listed statistical products include weather data for Budapest, Debrecen, Győr, Kecskemét, Kékestető, Miskolc, Napkor, Pogány, Siófok, Szeged and Szombathely (product identifiers 15.9.2.1–15.9.2.11, respectively).
- [c2,c3; supporting] The source given for the forest-related data is the Ministry Responsible for the Living Environment, Forest Management Department, Forest Measurement and Monitoring System (EMMRE).

### 15.1.1.39. Aszállyal érintett területek - KSH

https://www.ksh.hu/stadat_files/kor/hu/kor0039.html

- [c2,c3,c6; supporting] STADAT table 15.1.1.39 is titled “Aszállyal érintett területek” (areas affected by drought); the page offers XLSX and CSV table formats and has a displayed last-update date of 2026. június 19.
- [c2,c3,c4,c5,c6; supporting] The drought area series reports “Aszállyal érintett terület nagysága, ezer km²” and “aránya, %”; shown observations include the years 1985, 1990, 1995–1999, 2000–2025, but not every intervening year.
- [c2,c3,c6; supporting] The supplied drought table page identifies “Módszertan” and “Metainformációk” links, but the passage does not state the indicator’s method, definition, units, frequency or spatial support.

### Kzponti Statisztikai Hivatal

https://www.ksh.hu/stadat_szn

- [c1,c3,c6; supporting] The passage lists “6.4.1.3. Gabonafélék (2000–2016)” and “6.4.1.5. A kukorica termelése (2000–2016)”, each marked “Frissítve: 2017.01.25.”

### Kzponti Statisztikai Hivatal

https://www.ksh.hu/teruleti-adatok

- [c3,c4,c5; supporting] KSH summarizes territorial statistical data quarterly in Fókuszban a megyék and annually in the Területi statisztikai évkönyv and TÉR-KÉP publications.
- [c3,c4,c5; supporting] KSH territorial statistics provide data tied to territorial units and describe coverage that includes regions, counties, districts and settlements, as well as units differing from administrative boundaries, such as georeferenced data within settlements.
- [c1,c3,c6; supporting] The KSH site lists “Agrárcenzus-eredmények – Településszintű adatok” and “Agrárcenzus 2020.”
- [c2,c3,c6; supporting] The Magyar statisztikai évkönyv, 2025 provides an overview of Hungary’s demographic, social and economic processes, environmental characteristics and their changes over time, using approximately 500 tables, graphs and maps.
- [c1,c2,c3; supporting] The page identifies Központi Statisztikai Hivatal (KSH) and lists agriculture among its subject areas, as well as STADAT summary tables and a statistical information database among its data and publication resources.
- [c1,c2,c3,c6; supporting] The passages identify general KSH resources and territorial publications, but do not identify an original wheat or maize production/yield table, a drought indicator or environmental measurement dataset, or their crop- or indicator-specific metadata.

