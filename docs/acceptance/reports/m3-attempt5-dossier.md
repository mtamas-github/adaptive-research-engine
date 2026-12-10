# Run dossier — 81f50a7a-0cc0-49fd-be2a-631e12fc24ad

Question: What official data sources provide historical wheat and maize yields and drought indicators in Hungary, and at what geographical and historical levels can these datasets be meaningfully compared?

- **c1**: Identify official original statistical products providing historical wheat and maize production and yields in Hungary. Establish publisher, product/table identifier or original link, crop/measure definitions, units, geographical levels, actual first/latest covered periods and continuity, frequency, access and update practices. Distinguish production, harvested area and yield; do not infer unseen series or require downloading every historical observation.
- **c2**: Identify official original datasets providing historical drought indicators and relevant environmental measurements applicable to Hungary. Establish publisher/product identity, what each indicator or measurement means, units or index scale, spatial support, historical coverage, frequency/reference period, access and update practices. Distinguish observations, derived indices and modelled products; record inaccessible data honestly.
- **c3**: Establish material definitions, units, geographical granularity, historical coverage, frequency, access methods, revision/update practices and methodological qualifications for the identified crop and environmental products from their original tables or metadata. State which details are established and which remain unestablished; a link to an unread dataset is only an access lead.
- **c4**: Determine the evidenced overlapping geographical and temporal coverage at which the identified crop and drought/environmental datasets can meaningfully be compared. Identify compatible units of analysis, aggregation/reference periods and any required crosswalk or harmonisation. Qualify proposed alignment when originals do not establish it. Do not calculate correlations, join unseen data or infer causal relationships.
- **c5**: Identify material differences in definitions, crop/area denominators, spatial resolution/support, temporal reference periods, frequency, methodology, revisions and source vintages that affect comparability. Distinguish directly established comparability from supported qualified inference and unresolved alignment. Do not assume that similarly named measures or shared publisher coverage are equivalent.
- **c6**: Identify genuine material data gaps and limitations relevant to the original question, distinguishing unavailable, inaccessible, withheld, unprocessed and not-yet-established information. Preserve contrary evidence and source-specific qualifications; do not claim global absence from an unsuccessful search or demand an exhaustive inventory of every product.

## Outcome

- Stop reason: `resource_limit` after 4 round(s)
- Report kind: `partial_narrative`
- Started 2026-12-04T21:27:02.669846+00:00, ended 2026-12-04T21:39:50.839636+00:00, active seconds 768.186796083115

## Financial reconciliation

| Measure | Value |
|---|---|
| Approved ceiling | $2 |
| Ledger spend (reported usage) | $0.675971 |
| Ledger charged for unknown usage | $0 |
| Usage rows: reported | $0.675971 |
| Usage rows: estimated | $0 |
| Dispatches / settled | 101 / 101 |
| Reconciled | yes |

| Role | Dispatches | Cost |
|---|---|---|
| assessor | 3 | $0.004914 |
| extractor | 40 | $0.045003 |
| fetch | 24 | $0.0 |
| planner | 1 | $0.00038 |
| search | 24 | $0.384 |
| verifier | 8 | $0.210584 |
| writer | 1 | $0.03109 |

## Coverage assessment (final)

### c1 — partial

KSH STADAT is identified as the publisher of tables distinguishing harvested area (19.1.1.12), production quantity (19.1.1.15), and average yield (19.1.1.18) for important field crops; county/region production tables are listed for wheat (19.1.2.4) and maize (19.1.2.5). KSH offers machine-readable current and archived data through an unauthenticated API. The evidence does not establish the crop tables’ actual coverage, units, detailed definitions, frequency, or continuity.

- Gap: The tables’ original metadata do not establish units, crop and measure definitions, or the first and latest periods covered.
- Gap: Update frequency, historical revision practice, and continuity are not established; county/region classification changes are noted but not crosswalked for the series.

### c2 — partial

Copernicus EDO’s Combined Drought Indicator (CDI) integrates SPI, soil-moisture anomaly (SMA), and FAPAR anomaly to classify drought and vegetation/crop stress. Its raster maps are reported available from 2012 to present, updated every 10 days, in WGS84 at around 5 km at the Equator. SPI-3 is described as a three-month accumulation measure. HungaroMet’s directory lists station and daily/monthly climate-observation products, but the evidence does not establish their variables, units, historical starts, or drought-index status.

- Gap: The CDI component scales, full spatial and temporal metadata, access details for underlying data, and product revision history are not established.
- Gap: The observation products’ specific measurements, units, station coverage, historical periods, access restrictions, and update practices remain unspecified; applicability to Hungary is not documented in detail.

### c3 — partial

Established details include the separate KSH table identifiers for area, production, and yield; API access to current and archived machine-readable data; CDI’s component indicators, approximate raster resolution and coordinate system, and reported update interval. The yearbook symbol notes distinguish preliminary, revised, unavailable, confidential, and limited-comparability entries. These excerpts do not establish the full original-table definitions, units, coverage, or revision practices.

- Gap: Crop-table metadata are needed for units, definitions, coverage, frequency, and historical revisions.
- Gap: Environmental product metadata are needed for component scales, full reference periods, historical coverage, revisions, and access to the underlying data.
- Gap: The supplied evidence does not establish how the table’s classifications or geographic levels change across the full series.

### c4 — partial

A potential comparison is indicated between annual KSH crop statistics and CDI products available from 2012 onward, with CDI represented as approximately 5 km raster data. However, the evidence does not establish the crop tables’ actual covered years or county/region boundaries for each year, nor a shared temporal or spatial unit. It therefore does not establish an evidenced overlap or a valid aggregation scheme.

- Gap: Actual first/latest periods for the crop tables and environmental series are needed to establish overlap.
- Gap: A documented spatial crosswalk or aggregation method is needed to relate CDI grid cells to KSH county/region statistics, including historical boundary changes.
- Gap: Compatible temporal reference periods and any required aggregation of 10-day CDI data to crop-year periods are not established.

### c5 — partial

The evidence distinguishes harvested area, production quantity, and average yield as separate KSH tables; CDI is a derived indicator integrating SPI, SMA, and FAPAR anomaly rather than a crop-yield observation. CDI is raster-based at approximately 5 km, while KSH tables include county/region levels. KSH territorial classifications changed, and yearbook symbols flag preliminary, revised, unavailable, confidential, or limited-comparability data. Direct alignment of definitions, denominators, time periods, or vintages is not established.

- Gap: Crop table definitions, yield denominators, units, and revision history are missing, as are the CDI component scales and full methodology/vintage history.
- Gap: No evidence establishes a geographic crosswalk or temporal harmonisation between crop statistics and CDI products.
- Gap: The relationship of earlier and current territorial classifications to the crop series is not established.

### c6 — partial

The evidence documents specific limitations: some table symbols indicate unknown, unavailable, confidential, preliminary, or revised data; the yearbook notes breaks that limit comparability. KSH microdata access is described for selected farm-statistics years, but not as a substitute for established crop-yield time series. The excerpts do not establish several original-table and environmental metadata details; that is an evidentiary gap, not proof that the data are unavailable.

- Gap: It is not established which crop-series observations are missing, confidential, preliminary, or revised, or whether specific requested historical data are inaccessible or withheld.
- Gap: The environmental dataset access and coverage limitations for Hungary are not established beyond the stated CDI availability summary.
- Gap: The supplied excerpts do not distinguish unprocessed information from information absent from the source products.

## Execution history

| # | Time (UTC) | Role | Model | Status | In/out tokens | Cost | Detail |
|---|---|---|---|---|---|---|---|
| 1 | 21:27:02 | planner | gpt-6-luna | completed | 831/592 | 0.00038 |  |
| 2 | 21:27:09 | search |  | completed |  | 0.016 | site:ksh.hu/stadat búza kukorica termésátlag termelés betakarított terület megye idősor módszertan (hu; 10 results) |
| 3 | 21:27:16 | search |  | completed |  | 0.016 | Copernicus European Drought Observatory Hungary historical drought indicators CDI soil moisture SPI data coverage methodology (en; 10 results) |
| 4 | 21:27:20 | search |  | completed |  | 0.016 | site:ksh.hu mezőgazdasági statisztikai adatok gabonafélék termésátlag táblák területi adatok adatfrissítés (hu; 10 results) |
| 5 | 21:27:26 | search |  | completed |  | 0.016 | Hungary drought indicators historical data comparison county crop yield spatial temporal alignment official dataset metadata (en; 10 results) |
| 6 | 21:27:28 | search |  | completed |  | 0.016 | KSH STADAT wheat maize yield production harvested area county historical time series definitions units methodology (en; 10 results) |
| 7 | 21:27:31 | search |  | completed |  | 0.016 | HungaroMet aszálymonitoring adatok aszályindex történeti adatsor térbeli felbontás módszertan (hu; 10 results) |
| 8 | 21:27:36 | fetch |  | completed |  | 0.0 | https://ksh.hu/stadat_files/mez/hu/mez0012.html |
| 9 | 21:27:39 | fetch |  | completed |  | 0.0 | https://drought.emergency.copernicus.eu/data/factsheets/factsheet_combinedDroughtIndicator_v4.pdf |
| 10 | 21:27:42 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/s/kiadvanyok/a-hazai-mezogazdasag-teljesitmenye-2024-ben-mezogazdasagi-szamlarendszer-2024/index.html |
| 11 | 21:27:43 | fetch |  | completed |  | 0.0 | https://ksh.hu/stadat_files/mez/hu/mez0018.html |
| 12 | 21:27:44 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xftp/idoszaki/evkonyv/mezogazdasagi_evkonyv_2013.pdf |
| 13 | 21:27:51 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_files/mez/hu/mez0073.html |
| 14 | 21:27:52 | extractor | gpt-6-luna | completed | 6641/2456 | 0.001893 |  |
| 15 | 21:28:08 | extractor | gpt-6-luna | completed | 4254/2129 | 0.00149 |  |
| 16 | 21:28:21 | extractor | gpt-6-luna | completed | 5370/2092 | 0.001583 |  |
| 17 | 21:28:33 | extractor | gpt-6-luna | completed | 6038/1294 | 0.001251 |  |
| 18 | 21:28:42 | extractor | gpt-6-luna | completed | 6177/1489 | 0.001363 |  |
| 19 | 21:28:52 | extractor | gpt-6-luna | completed | 7027/1533 | 0.00147 |  |
| 20 | 21:29:02 | extractor | gpt-6-luna | completed | 6484/937 | 0.001117 |  |
| 21 | 21:29:09 | extractor | gpt-6-luna | completed | 6798/1082 | 0.001221 |  |
| 22 | 21:29:16 | extractor | gpt-6-luna | completed | 6546/472 | 0.000891 |  |
| 23 | 21:29:21 | extractor | gpt-6-luna | completed | 7774/898 | 0.001227 |  |
| 24 | 21:29:27 | extractor | gpt-6-luna | completed | 8555/346 | 0.001029 |  |
| 25 | 21:29:31 | extractor | gpt-6-luna | completed | 8570/441 | 0.001078 |  |
| 26 | 21:29:34 | extractor | gpt-6-luna | completed | 2945/291 | 0.00044 |  |
| 27 | 21:29:37 | verifier | gpt-6.1-terra | completed | 19695/2131 | 0.03035 |  |
| 28 | 21:30:07 | verifier | gpt-6.1-terra | completed | 19720/1941 | 0.029425 |  |
| 29 | 21:30:36 | verifier | gpt-6.1-terra | completed | 15948/1115 | 0.021523 |  |
| 30 | 21:30:52 | assessor | gpt-6-luna | completed | 5077/2325 | 0.001671 |  |
| 31 | 21:31:08 | search |  | completed |  | 0.016 | site:ksh.hu "19.1.2.4" búza termelése vármegye régió módszertan (hu; 10 results) |
| 32 | 21:31:15 | search |  | completed |  | 0.016 | site:drought.emergency.copernicus.eu CDI data metadata version history update methodology download (en; 10 results) |
| 33 | 21:31:17 | search |  | completed |  | 0.016 | site:ksh.hu "19.1.1.12" módszertan mértékegység frissítés (hu; 10 results) |
| 34 | 21:31:22 | search |  | completed |  | 0.016 | site:ec.europa.eu Eurostat NUTS Hungary county regional boundaries historical correspondence agricultural statistics (en; 10 results) |
| 35 | 21:31:28 | search |  | completed |  | 0.016 | site:data.ksh.hu wheat maize table metadata missing confidential revisions coverage (en; 1 results) |
| 36 | 21:31:30 | search |  | completed |  | 0.016 | site:odp.met.hu aszály mérési adatok történeti adatsor felbontás módszertan letöltés (hu; 3 results) |
| 37 | 21:31:33 | fetch |  | completed |  | 0.0 | https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Agriculture_statistics_at_regional_level |
| 38 | 21:31:35 | fetch |  | completed |  | 0.0 | https://data.ksh.hu/en/documentation |
| 39 | 21:31:35 | fetch |  | completed |  | 0.0 | https://odp.met.hu/climate/observations_hungary |
| 40 | 21:31:36 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_files/mez/hu/mez0071.html |
| 41 | 21:31:38 | fetch |  | completed |  | 0.0 | https://drought.emergency.copernicus.eu/data/reports/new/GDO-EDODroughtNews202308_Europe_JRC135032.pdf |
| 42 | 21:31:40 | fetch |  | completed |  | 0.0 | https://ec.europa.eu/eurostat/statistics-explained/index.php?oldid=86935&title=Agriculture_statistics_at_regional_level |
| 43 | 21:31:41 | extractor | gpt-6-luna | completed | 4006/332 | 0.000567 |  |
| 44 | 21:31:46 | extractor | gpt-6-luna | completed | 3900/324 | 0.000552 |  |
| 45 | 21:31:49 | extractor | gpt-6-luna | completed | 3715/348 | 0.000546 |  |
| 46 | 21:31:52 | extractor | gpt-6-luna | completed | 5668/1716 | 0.001425 |  |
| 47 | 21:32:03 | extractor | gpt-6-luna | completed | 7710/1073 | 0.001308 |  |
| 48 | 21:32:11 | extractor | gpt-6-luna | completed | 7610/1334 | 0.001428 |  |
| 49 | 21:32:19 | extractor | gpt-6-luna | completed | 4148/1573 | 0.001202 |  |
| 50 | 21:32:29 | extractor | gpt-6-luna | completed | 4450/1853 | 0.001372 |  |
| 51 | 21:32:40 | extractor | gpt-6-luna | completed | 4128/1987 | 0.001407 |  |
| 52 | 21:32:50 | extractor | gpt-6-luna | completed | 3801/388 | 0.000575 |  |
| 53 | 21:32:54 | extractor | gpt-6-luna | completed | 4025/299 | 0.000552 |  |
| 54 | 21:32:57 | extractor | gpt-6-luna | completed | 3753/356 | 0.000554 |  |
| 55 | 21:33:00 | extractor | gpt-6-luna | completed | 2481/292 | 0.000395 |  |
| 56 | 21:33:03 | verifier | gpt-6.1-terra | completed | 28524/2798 | 0.042514 |  |
| 57 | 21:33:44 | verifier | gpt-6.1-terra | completed | 17459/1924 | 0.027079 |  |
| 58 | 21:34:11 | verifier | gpt-6.1-terra | completed | 8387/1055 | 0.013662 |  |
| 59 | 21:34:27 | assessor | gpt-6-luna | completed | 5274/2124 | 0.00159 |  |
| 60 | 21:34:41 | search |  | completed |  | 0.016 | site:ksh.hu/stadat "19.1.1.15" mértékegység időszak termelés (hu; 10 results) |
| 61 | 21:34:46 | search |  | completed |  | 0.016 | site:drought.emergency.copernicus.eu CDI v4.1.1 dataset metadata download historical data 10 day (en; 10 results) |
| 62 | 21:34:48 | search |  | completed |  | 0.016 | site:ksh.hu "19.1.1.12" mértékegység időszak módszertan (hu; 10 results) |
| 63 | 21:34:53 | search |  | completed |  | 0.016 | site:ec.europa.eu Hungary NUTS county boundary correspondence historical agricultural statistics (en; 10 results) |
| 64 | 21:34:57 | search |  | completed |  | 0.016 | site:drought.emergency.copernicus.eu CDI v4.1.1 methodology version changes revisions (en; 10 results) |
| 65 | 21:35:00 | search |  | completed |  | 0.016 | site:data.ksh.hu búza kukorica adatok hiányzó bizalmas előzetes revideált idősor (hu; 1 results) |
| 66 | 21:35:03 | fetch |  | completed |  | 0.0 | https://ec.europa.eu/eurostat/cache/metadata/EN/ef_simsif23_hu.htm |
| 67 | 21:35:06 | fetch |  | completed |  | 0.0 | https://data.ksh.hu/dokumentacio |
| 68 | 21:35:06 | fetch |  | completed |  | 0.0 | https://ksh.hu/stadat_files/mez/hu/mez0015.html |
| 69 | 21:35:11 | fetch |  | completed |  | 0.0 | https://drought.emergency.copernicus.eu/data/wcs-service |
| 70 | 21:35:12 | fetch |  | completed |  | 0.0 | https://ec.europa.eu/eurostat/web/nuts/correspondence-tables |
| 71 | 21:35:15 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/stadat_files/ipa/hu/ipa0035.html |
| 72 | 21:35:16 | extractor | gpt-6-luna | completed | 3993/453 | 0.000626 |  |
| 73 | 21:35:20 | extractor | gpt-6-luna | completed | 4033/1240 | 0.001024 |  |
| 74 | 21:35:27 | extractor | gpt-6-luna | completed | 3931/1795 | 0.001291 |  |
| 75 | 21:35:37 | extractor | gpt-6-luna | completed | 5461/1907 | 0.0015 |  |
| 76 | 21:35:48 | extractor | gpt-6-luna | completed | 6727/1987 | 0.001667 |  |
| 77 | 21:36:00 | extractor | gpt-6-luna | completed | 4902/1059 | 0.00102 |  |
| 78 | 21:36:07 | extractor | gpt-6-luna | completed | 7000/320 | 0.00086 |  |
| 79 | 21:36:10 | extractor | gpt-6-luna | completed | 3977/275 | 0.000536 |  |
| 80 | 21:36:13 | verifier | gpt-6.1-terra | completed | 17833/1828 | 0.026973 |  |
| 81 | 21:36:41 | verifier | gpt-6.1-terra | completed | 11843/1443 | 0.019058 |  |
| 82 | 21:37:04 | assessor | gpt-6-luna | completed | 5811/2142 | 0.001653 |  |
| 83 | 21:37:18 | search |  | completed |  | 0.016 | site:ksh.hu búza termésátlag betakarított terület módszertan revideált adatok STADAT (hu; 10 results) |
| 84 | 21:37:21 | search |  | completed |  | 0.016 | site:drought.emergency.copernicus.eu CDI v4.1.1 metadata indicator scale download archive Hungary (en; 10 results) |
| 85 | 21:37:24 | search |  | completed |  | 0.016 | site:ksh.hu STADAT búza kukorica termésátlag módszertan mértékegység idősor revízió (hu; 10 results) |
| 86 | 21:37:27 | search |  | completed |  | 0.016 | site:ec.europa.eu/eurostat Hungary NUTS classification historical correspondence county regions (en; 10 results) |
| 87 | 21:37:29 | search |  | completed |  | 0.016 | site:ksh.hu/stadat "19.1.1.18" búza kukorica mértékegység időszak módszertan (hu; 10 results) |
| 88 | 21:37:33 | search |  | completed |  | 0.016 | site:joint-research-centre.ec.europa.eu Combined Drought Indicator CDI data metadata time series revision (en; 10 results) |
| 89 | 21:37:39 | fetch |  | completed |  | 0.0 | https://joint-research-centre.ec.europa.eu/european-and-global-drought-observatories/current-drought-situation-europe_en |
| 90 | 21:37:40 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn007a.html |
| 91 | 21:37:41 | fetch |  | completed |  | 0.0 | https://www.ksh.hu/statszemle_archive/all/2020/2020_06/2020_06_719.pdf |
| 92 | 21:37:44 | fetch |  | completed |  | 0.0 | https://ksh.hu/stadat_files/mez/hu/mez0018.html |
| 93 | 21:37:45 | fetch |  | completed |  | 0.0 | https://joint-research-centre.ec.europa.eu/european-and-global-drought-observatories/current-drought-situation-europe_en?prefLang=nl |
| 94 | 21:37:46 | fetch |  | completed |  | 0.0 | https://drought.emergency.copernicus.eu/tumbo/edo/map?prodCode=cdiad |
| 95 | 21:37:48 | extractor | gpt-6-luna | completed | 3920/1457 | 0.001121 |  |
| 96 | 21:37:56 | extractor | gpt-6-luna | completed | 3983/1669 | 0.001233 |  |
| 97 | 21:38:06 | extractor | gpt-6-luna | completed | 3964/2050 | 0.001422 |  |
| 98 | 21:38:17 | extractor | gpt-6-luna | completed | 4009/2102 | 0.001452 |  |
| 99 | 21:38:29 | extractor | gpt-6-luna | completed | 3881/2041 | 0.001409 |  |
| 100 | 21:38:40 | extractor | gpt-6-luna | completed | 7085/2395 | 0.001906 |  |
| 101 | 21:38:54 | writer | gpt-6.1-terra | completed | 11740/3870 | 0.03109 |  |

Assessments saved: round 1 at 21:31:08, round 2 at 21:34:41, round 3 at 21:37:18

## Sources refused by the source policy

| Host | Results refused |
|---|---|
| www.nature.com | 1 |
| www.knbs.or.ke | 1 |
| www.facebook.com | 1 |
| pmc.ncbi.nlm.nih.gov | 1 |
| link.springer.com | 1 |
| www.earthdata.nasa.gov | 1 |
| kozter.com | 1 |
| nhess.copernicus.org | 1 |
| www.mdpi.com | 1 |
| www.earthstat.org | 1 |
| www.radio7.hu | 1 |

## Evidence inventory

Links by verification status: rejected 47, verified 105, unverified 107

Verified links only, grouped by source document.

### Nagy értékű adatkészletek – Központi Statisztikai Hivatal

https://data.ksh.hu/dokumentacio

- [c1,c2,c3; supporting] The KSH API documentation says the API provides access to current and archived statistical data in machine-readable, open formats, requires no authentication, and has base URL https://data.ksh.hu/.

### Combined Drought Indicator (CDI)

https://drought.emergency.copernicus.eu/data/factsheets/factsheet_combinedDroughtIndicator_v4.pdf

- [c2,c3,c4,c5; supporting] CDI crop masks are collections of 10-day gridded binary maps indicating crop presence or absence during the growing season, used to limit analysis of negative FAPAR anomalies in crop fields to that season. CDIv4's dynamic snow masking uses a gridded binary map for each 10-day period to indicate snow presence or absence; when snow is detected, corresponding soil-moisture and FAPAR anomalies are excluded from the CDI.
- [c2,c3,c4,c6; supporting] CDI maps are available from 2012 to present, are regularly updated every 10 days, and are freely available to final users through the European Drought Observatory website. The passage says CDI maps and data have been produced operationally since 2012.
- [c2,c3,c5; supporting] CDIv4 was released in June 2024 and added dynamic snow masks and a new Soil Moisture Index Anomaly input dataset based on EFAS version 5. CDIv4.1, dated February 2026, filters extreme FAPAR Anomaly conditions due to excessive moisture. CDI version 4.1.1, dated July 2026, accounts for the transition from SuomiNPP to NOAA-21 in the satellite data source for the FAPAR Anomaly component.
- [c2,c3; supporting] Copernicus EDO’s Combined Drought Indicator (CDI), version v4.1.1, is used to monitor drought and its stress on vegetation and crops in Europe. It integrates SPI, Soil Moisture Index Anomaly (SMA), and FAPAR anomaly to identify drought classes and their extent, particularly in vegetated areas, including areas at risk, already affected, or recovering.
- [c2,c3,c4,c5; supporting] Each CDI map pixel summarizes the simultaneous values of SPI, SMA and FAPAR indicators at a 10-day period T and the CDI class assigned to that pixel in the previous 10-day period T-1. The algorithm assigns one of seven classes; the primary drought classes are Watch, Warning and Alert, and the other classes include No drought and recovery stages.
- [c2,c3,c5,c6; supporting] FAPAR is the fraction of incident solar radiation absorbed by land vegetation for photosynthesis; the CDI uses satellite-derived FAPAR anomalies. The passage does not state the FAPAR anomaly units, spatial resolution, historical coverage or access and update practices.
- [c2,c3,c5; supporting] In the CDI classification, Watch is issued at SPI-1 ≤ -2 or SPI-3 ≤ -1; Warning is associated with SMA ≤ -1; and Alert with FAPAR anomaly ≤ -1, usually in combination with precipitation deficit and negative soil moisture anomalies. These are indicator thresholds, not crop-yield measurements.
- [c2,c3,c5; supporting] In the CDI conceptual framework for pixels where crop masks are applied, negative FAPAR anomalies are not involved when crop fields are out of the growing season; for pixels where snow masks are applied, negative SMA and FAPAR anomalies are not involved when snow is observed on the ground.
- [c2,c3,c5; supporting] The CDI combines precipitation, soil-moisture and vegetation-greenness anomalies. Its SPI input represents deviation of cumulated precipitation from a reference baseline and is calculated at 30-day (SPI-1) and 90-day (SPI-3) timescales using ERA5 reanalysis precipitation data. The stated critical thresholds are -1 for SPI-3 and -2 for SPI-1.
- [c2,c3,c4,c5; supporting] The CDI dataset consists of raster maps in WGS84 (EPSG:4326), with spatial resolution around 5 km at the Equator; its stated geographic bounding box is xmin -25, xmax 51, ymin 22, ymax 72.
- [c2,c3,c4,c5,c6; supporting] The CDI is an algorithmic classification based on indicator values and prior-period CDI class. Snow masks exclude soil-moisture and vegetation anomalies where those inputs are considered unreliable, while crop masks exclude negative FAPAR anomalies. Vegetation changes may also result from non-drought stressors such as disease, pests, hail or flooding, so an Alert or vegetation anomaly is not uniquely attributable to drought.
- [c2,c3; supporting] The Copernicus European Drought Observatory (EDO) describes a Combined Drought Indicator (CDI) framework; for its conceptual framework, "0" represents "(SPI-1 > -2) AND (SPI-3 > -1)" and "1" represents "(SPI-1 < -2) OR (SPI-3 < -1)".
- [c3; supporting] The EDO document states that its last update was 2026/07/24.
- [c2,c3,c5; supporting] The EDO passage describes FAPAR anomaly as satellite-derived and based on reflected solar radiation in optical (visible and infrared) wavelengths; it says clouds are generally masked out, but low clouds may go undetected and cause erroneous indicator values.
- [c2,c3,c5,c6; supporting] The factsheet describes SPI at a temporal scale of 10 days and identifies the CDI inputs as SPI, SMA and FAPAR anomaly; it does not specify units or index scales for those inputs in the supplied passage.
- [c2,c3,c5; supporting] The passage distinguishes meteorological drought (prolonged precipitation deficit), agricultural drought (severe soil moisture anomalies with negative impacts on vegetation and crops), and hydrological drought (water deficit affecting rivers, lakes, reservoirs and groundwater).
- [c2,c3,c6; supporting] The passage lists EDO/JRC dataset links for fAPAR Anomaly and Crop masks, but the excerpt gives no dataset metadata establishing their historical coverage, units or scale, spatial support, frequency, or update practices.
- [c2,c3,c5; supporting] The passage says 10–20 days of water stress could severely affect final crop production, and characterizes CDI’s 10-day update frequency as reasonable for monitoring crop stress.
- [c2,c3,c5; supporting] The passage says LISFLOOD hydrological-model soil-moisture anomalies are not reliable in snow-covered areas and that drought signals there can be misleading; where snow masks are applied in CDIv4, the example’s Warning and Alert signals disappear, while CDIv3 and CDIv4 spatial patterns are almost identical when negative soil-moisture anomalies appear on snow ground.
- [c2,c3,c5; supporting] The passage says soil moisture is estimated by hydrological simulations and has low reliability in snow-covered regions, especially where the snow season is long; it also says the CDI crop masks are static and generic, with each crop cell’s growing-season start and end fixed from year to year, while snow masks are dynamic.
- [c2,c3,c5; supporting] The passage states that CDI maps and data have been produced operationally since 2012 and that version 3 was released in March 2023; it does not establish the full change history or revision practices for the current v4.1.1 product.

### [PDF] Drought in Europe August 2023

https://drought.emergency.copernicus.eu/data/reports/new/GDO-EDODroughtNews202308_Europe_JRC135032.pdf

- [c2,c3,c5; supporting] Satellite-based fAPAR monitors the fraction of solar energy absorbed by leaves and is a measure of vegetation health and growth; negative fAPAR anomalies relative to the long-term average are associated with negative impacts on vegetation.
- [c2,c3; supporting] Soil Moisture Anomaly assesses deviations from normal conditions of root zone water content and is described as a direct measure of drought associated with difficulty for plants in extracting water from soil.
- [c2,c3,c5; supporting] The Heat and Cold Wave Index (HCWI) detects and monitors extreme-temperature anomalies. It is based on persistence for at least three consecutive days of daily minimum and maximum temperatures above the 90th percentile daily threshold for heat waves or below the 10th percentile daily threshold for cold waves. Location-specific daily thresholds are derived from a 30-year climatological baseline period (1991-2020), using GloFAS/ERA5 derived temperature data.
- [c2,c3,c5; supporting] The Indicator for Forecasting Unusually Wet and Dry Conditions provides early risk information for Europe and is computed from forecasted SPI-1, SPI-3, and SPI-6 derived from the ECMWF seasonal forecast system SEAS5.
- [c2,c3,c4,c6; supporting] The JRC Global Drought Observatory (GDO) of the Copernicus Emergency Management Service (CEMS) report presents a Soil Moisture Anomaly for mid-August 2023 and from April to July 2023; the report states that some areas in northern and eastern Europe had values below -2, corresponding to the driest class of this indicator. The passage does not establish Hungary-specific coverage or the indicator’s units, spatial support, or historical series.
- [c2,c3,c5; supporting] The Low-Flow Index (LFI) is based on daily river water discharge simulated by the LISFLOOD hydrological model. It captures consecutive periods of unusually low streamflow by comparing the consequent water deficit during those periods with historical climatological conditions.
- [c2,c3,c4,c5; supporting] The Standardized Precipitation Index (SPI) provides information on the intensity and duration of precipitation deficit or surplus; lower, more negative SPI indicates more intense drought. It can be computed for different accumulation periods: 3-month is often used to evaluate agricultural drought and 12-month or 24-month for hydrological drought.
- [c2,c3,c6; supporting] The passage begins describing the European Drought Observatory’s Combined Drought Indicator (CDI) as an indicator used to identify areas that may be affected by agricultural drought and says it is derived by combining the Standardized Precipitation... The description is truncated and does not establish the full derivation or Hungary-specific coverage.
- [c3,c5,c6; supporting] The report cautions that its products are under constant development and may change at any time without notice.
- [c2,c3; supporting] The report depicts LFI for mid-August 2023 on a scale from 0 (no drought) to 1 (very high drought hazard).
- [c2,c3,c5; supporting] The report describes a Heat and Cold Wave Index (HCWI) figure as showing heatwave duration in days, computed on 21 August 2023; it does not give the index scale or detailed methodology in this passage.
- [c2,c3,c4,c5,c6; supporting] The report describes an 8-week forecast of river-flow anomalies for September-October 2023. Its high and low probability thresholds refer to the 90th and 10th percentiles of simulated discharge from a 29-year model climatology run (1991 - 2019). The displayed regions were formed by merging basins along hydro-climatic boundaries. Results are based on LISFLOOD hydrological model outputs driven by 51 ensemble members of the ECMWF SEAS5 seasonal forecast; EFAS is identified as the source. The passage does not establish Hungary-specific coverage or compatibility with any crop geography.
- [c2,c3,c4,c5,c6; supporting] The report describes an Indicator for Forecasting Unusually Wet and Dry Conditions for August to October 2023, based on ECMWF SEAS5, and says the forecast uses a 1981-2016 baseline. The passage does not establish Hungary-specific coverage, the indicator’s units or spatial support, or historical observations.
- [c2,c3,c5; supporting] The report describes probability of river flow anomalies for 8 weeks (September-October 2023); high and low probability thresholds refer to the 90th and 10th percentiles of simulated discharge from a 29-year model climatology run (1991 - 2019).
- [c2,c3,c5; supporting] The report describes the Combined Drought Indicator (CDI) as based on a combination of indicators of precipitation, soil moisture, and vegetation conditions.
- [c2,c3,c4,c6; supporting] The report identifies the fAPAR anomaly as a satellite-derived indicator measuring photosynthetic activity of vegetation and presents it for mid-August 2023 and the end of each month from April to July 2023. It describes vegetation stress in parts of Europe, but does not establish Hungary-specific coverage, spatial support, units, or historical coverage.
- [c2,c3,c5; supporting] The report identifies versions for GDO/EDO indicators: LFI v.2.1.2; Soil Moisture Index (SMI) Anomaly (SMA) v.2.1.2; fAPAR Anomaly (VIIRS) v.1.0.0; Indicator for Forecasting Unusually Wet and Dry Conditions v.1.1.0; SPI (ERA5) v.1.0.0; and HCWI v.1.0.0.
- [c2,c3,c6; supporting] The report is titled “Drought in Europe - August 2023” and identifies the JRC Global Drought Observatory (GDO) of the Copernicus Emergency Management Service (CEMS); it states that GDO/EDO data are up to 20/08/2023 and gives https://edo.jrc.ec.europa.eu/gdo as the Global Drought Observatory address.
- [c2,c3,c4,c5,c6; supporting] The report presents 500hPa geopotential anomalies from ERA5, using baseline 1991-2020, for June and July 2023. It identifies the KNMI Climate Explorer as the source. The passage does not establish Hungary-specific coverage, units, spatial support, or a historical series.
- [c2,c3,c5; supporting] The report presents SPI-3 as an indicator computed for an accumulation period of 3 months; its figure describes the 3-month accumulation period ending in mid-August 2023.
- [c2,c3,c5; supporting] The report presents average temperature anomalies from ERA5 against baseline 1991-2020, for June 2023 and July 2023; the cited figure source is the KNMI Climate Explorer, https://climexp.knmi.nl.
- [c2,c3,c4,c6; supporting] The report states that the Low-Flow Index (LFI) shows critical hazard values in specified parts of Europe for mid-August 2023 and that LFI ranges from 0 (no drought) to 1 (very high drought hazard). It does not establish Hungary-specific coverage, spatial support, or historical coverage.
- [c2,c3,c4,c6; supporting] These passages do not establish the spatial support, historical coverage, frequency, access or update practices of the underlying drought/environmental datasets for Hungary, or an evidenced overlap with Hungarian wheat or maize statistics.

### WCS Service

https://drought.emergency.copernicus.eu/data/wcs-service

- [c2,c3; supporting] The EDO/GDO service page identifies WCS access for SPI ERA5 Short Term and Long Term, Combined Drought Indicator (CDI) v4.1, No Drought and Recovery CDI v.4, GRACE TWS Anomaly, forecasts of unusually wet and dry conditions (Multi-system), and SPI GPCC.
- [c2,c3,c4,c6; supporting] The passages identify drought products from the European Observatory and Global Observatory but do not establish their historical coverage, frequency beyond the named time-scale parameters, indicator scales or units, spatial resolution, or their specific applicability to Hungary.
- [c2,c3; supporting] The service provides WCS GetCoverage links that request GeoTIFF in EPSG:4326 for named indicator products and dates in 2026; for some products the request also specifies a timescale. If TIME is not set, the last available date is considered.
- [c2,c3,c6; supporting] The service warns that, because of a misconfiguration, WCS returns No Data values as 0 (zero), and recommends using the EDO-GDO Data Download service instead of WCS while the issue is being fixed.

### Farm structure (ef)

https://ec.europa.eu/eurostat/cache/metadata/EN/ef_simsif23_hu.htm

- [c1,c3,c4,c6; supporting] Farm statistics data of 2000, 2003, 2005, 2007, 2010, 2013, 2016, 2020 and 2023 are accessible for researchers through the described microdata access arrangements; the passage does not identify crop-specific yield variables or establish that these data are comparable with drought indicators.
- [c3,c6; supporting] For Integrated Farm Statistics, the passage says not-collected, not-significant, and not-existent variables are completed with 0; it does not identify whether any wheat, maize, or drought variables fall into those categories.
- [c3; supporting] IFS 2023 has no separate release calendar; its releases are covered by the HCSO release calendar.
- [c1,c3,c6; supporting] The passage identifies more detailed breakdowns of crops by species as a national user need for agricultural government organisations, research institutions, and universities; it does not specify which crop measures or historical series are available.
- [c1,c3,c6; supporting] The passage identifies the English-language publications “Integrated Farm Statistics data collection – IFS 2023, preliminary data” and “Integrated farm statistics data collection, 2023, finalised data,” and says an online dissemination database is accessible. It does not establish that these publications or the database provide historical wheat or maize production, harvested-area, or yield series.
- [c1,c2,c3,c6; supporting] The passage identifies “Metainformation - Farm structure - agriculture” as national reference metadata, but does not establish that it documents wheat or maize yield series or drought indicators.
- [c3,c5; supporting] The passage says the HCSO website publishes its data before international organisations publish transmitted data, and that those organisations follow their own release calendars and practices. It does not identify a crop-specific release or update schedule.
- [c3,c6; supporting] The passage says there is no national handbook on methodology and no national methodological papers for the described IFS collection.
- [c1,c2,c6; supporting] The passage states that all user needs are met at national and European levels, but does not specify whether this includes historical wheat and maize yield series or drought indicators.
- [c1,c3,c5; supporting] The passage states that national data are disseminated every 3-4 years. It does not establish that this frequency applies to historical wheat or maize production, harvested-area, or yield data.

### Correspondence tables - NUTS - Nomenclature of territorial units for statistics - Eurostat

https://ec.europa.eu/eurostat/web/nuts/correspondence-tables

- [c3,c4,c5; supporting] Eurostat states that all its regional statistics refer to NUTS, while some data collections use postcodes; it created a link between postcodes and NUTS level 3 codes to use information originally coded only by postcodes.
- [c3,c4,c5; supporting] Eurostat’s correspondence tables map NUTS regions at different classification levels to administrative and non-administrative territorial units. The table is stated to be based on NUTS 2027 and LAU 2025 and was last updated 27 April 2026.
- [c3,c4; supporting] For Hungary, the correspondence table lists 3 NUTS 1 units, 8 NUTS 2 units, 20 NUTS 3 units and 3 155 LAU units.

### Index of /climate/observations_hungary

https://odp.met.hu/climate/observations_hungary/

- [c2,c3,c6; supporting] The Hungarian Meteorological Data Centre directory lists climate-observation products including automatic-station measurements at 10-minute, daily and hourly intervals; national daily averages; daily rain-gauge-station data; and monthly automatic-station data. It also lists station metadata. The passage does not identify a drought index or establish the variables, units, spatial coverage or historical start dates of these products.

### Mezőgazdasági statisztikai évkönyv, 2013

https://www.ksh.hu/docs/hun/xftp/idoszaki/evkonyv/mezogazdasagi_evkonyv_2013.pdf

- [c1,c3; supporting] In that volume-indices table, “Wheat and spelt” is 110.1, 97.2 and 126.5 for 2011, 2012 and 2013, respectively; “Grain maize” is 116.5, 60.0 and 142.7 for those years, respectively.
- [c1,c3,c5; supporting] The 2013 Statistical Yearbook of Agriculture includes an economic-accounts table titled “Economic accounts for agriculture, volume indices,” with annual entries for 2011, 2012 and 2013. It labels the index base “previous year = 100.0” and lists “Wheat and spelt” and “Grain maize” separately. These are volume indices, not stated yield or production-level measures.
- [c1,c3,c6; supporting] The contents list includes table 1.16, “Production of main crops,” and table 1.19, “Production per hectare of agricultural area.” The contents do not establish the tables’ crop-specific definitions, units, geographical levels, or covered periods.
- [c1,c3; supporting] The economic-accounts excerpt gives wheat and spelt values of 203 832, 238 594, and 241 539 million HUF, and grain maize values of 388 228, 278 819, and 341 820 million HUF, for 2011, 2012, and 2013, respectively.
- [c1,c3,c5; supporting] The economic-accounts production account reports monetary values for wheat and spelt, soft wheat and spelt, durum wheat, grain maize, and fodder maize; it does not report crop yields in this excerpt. Grain maize and fodder maize are separately listed.
- [c1,c2,c3,c6; supporting] The publication is titled “Mezőgazdasági statisztikai évkönyv, 2013” (“Statistical Yearbook of Agriculture, 2013”) and its contents list chapters on crops and horticultural products, agri-environmental data, and meteorological data. The excerpt does not establish specific wheat/maize or drought tables, measures, units, or coverage.
- [c3,c5,c6; supporting] The yearbook’s symbol explanations state that “+” denotes preliminary data, “R” revised data, “..” data not available, “...” confidential data closed with data security barriers, and a marked break in series indicates limited comparability.

### A hazai mezőgazdaság teljesítménye 2024-ben (Mezőgazdasági számlarendszer, 2024) – Központi Statisztikai Hivatal

https://www.ksh.hu/s/kiadvanyok/a-hazai-mezogazdasag-teljesitmenye-2024-ben-mezogazdasagi-szamlarendszer-2024/index.html

- [c1,c3,c4,c5; supporting] In 2024, maize was harvested from 883 thousand hectares, an area 15% larger than in 2023, and 5.3 million tons were harvested, 15% less than in 2023.
- [c1,c3,c4,c5,c6; supporting] In 2024, wheat’s harvested area decreased by 12% and its production quantity decreased by 11%; the passage gives no absolute wheat area or production quantity.
- [c1,c3,c4,c5; supporting] In the report’s account of 2024, cereals were harvested from 2.3 million hectares and yielded 12.7 million tons; compared with the previous year, harvested area fell by 152 thousand hectares and production fell by 16%.
- [c2,c4,c6; supporting] The passage states that in 2022 the value of an agricultural indicator fell, partly as a consequence of drought affecting the whole country. It does not identify a drought dataset or indicator, or give a drought measurement, unit, spatial resolution, or reference period.
- [c3,c5; supporting] The report describes a long-term trend for agricultural output value as calculated using a linear trend over the past 10 years; it does not identify this as a crop-yield series or a drought indicator.

### 19.1.1.12. Fontosabb szntfldi nvnyek betakartott terlete

https://www.ksh.hu/stadat_files/mez/hu/mez0012.html

- [c1,c3,c5,c6; supporting] The displayed annual table continues through 2025 and includes a 2026 row. The passage does not identify the measure or units; its legend says “..” means data are not known, 0 means the indicator value is so small that it rounds to zero, and blue numbers indicate preliminary data.
- [c1,c3,c6; supporting] The displayed annual table has crop headings including “Búza” and “Kukorica” and rows beginning in 1990; the passage does not identify the table’s measure or units.
- [c3,c5,c6; supporting] The page identifies “METO'08” among the classifications and explains that “..” means the data are not known, 0 means the indicator value is so small that it rounds to zero, and blue numbers indicate preliminary data.

### 19.1.1.15. Fontosabb szntfldi nvnyek termsmennyisge

https://www.ksh.hu/stadat_files/mez/hu/mez0015.html

- [c3,c5; supporting] A footnote says that from 2004 chickpeas are included together with another category; the supplied fragment does not establish which crop column or measure the footnote qualifies.
- [c1,c3,c6; supporting] A table fragment lists annual figures under the crop headings “Búza” (wheat) and “Kukorica” (maize), among other crops, for 1990–1996; the passage does not identify the figures’ measure or units.
- [c1,c3; supporting] KSH table 19.1.1.15, “Fontosabb szántóföldi növények termésmennyisége,” reports production quantities in tonnes; its listed download formats are XLSX and CSV.
- [c1,c3,c4; supporting] KSH’s database-related description lists “Fontosabb szántóföldi növények és zöldségfélék, valamint a gyep és a nád terméseredményei, 2009-től” (results for important field crops and vegetables, and grassland and reed, from 2009).
- [c1,c3,c4; supporting] The listed KSH tables include 19.1.2.4, “A búza termelése vármegye és régió szerint” (wheat production by vármegye and region), and 19.1.2.5, “A kukorica termelése vármegye és régió szerint” (maize production by vármegye and region).
- [c1,c3,c5; supporting] The listed last update for table 19.1.1.15 is 2026. szeptember 30.
- [c1,c3,c6; supporting] The passage includes the title “Magyar statisztikai évkönyv, 2016 – grafikonok” (Hungarian Statistical Yearbook, 2016 – charts), but does not establish that the adjacent annual crop table is from that product.
- [c3,c6; supporting] The table legend defines “..” as data not known and says a blue number is a preliminary datum; it does not identify which figures are blue in the supplied text.
- [c1,c3,c5; supporting] The table listing identifies related KSH tables for harvested area (19.1.1.12), production quantity (19.1.1.15), and average yield (19.1.1.18) for important field crops, distinguishing these measures by table.

### 19.1.1.18. Fontosabb szntfldi nvnyek termstlaga

https://www.ksh.hu/stadat_files/mez/hu/mez0018.html

- [c1,c3,c4; supporting] The Hungarian-language listing identifies a Statistical Information Database data group titled “Fontosabb szántóföldi növények és zöldségfélék, valamint a gyep és a nád terméseredményei” (yields/results of major field crops and vegetables, and grass and reed), available “2009-től” (from 2009), and presents it under data by county and region.
- [c1,c3,c4,c5; supporting] The listed related STADAT tables include 19.1.1.12, harvested area of important arable crops; 19.1.1.15, production quantity of important arable crops; and 19.1.2.4, wheat production by county and region and 19.1.2.5, maize production by county and region. The passage does not establish the periods, units, definitions, or update practices of those tables.
- [c1,c3,c4,c6; supporting] The table lists annual entries from 1990 through 1999 under crop headings that include wheat (“Búza”) and maize (“Kukorica”); the excerpt does not identify the table’s measure, units, publisher, or geographical level.
- [c1,c3,c6; supporting] The table page offers XLSX and CSV options, links to methodology and classifications, and reports “Utolsó frissítés: 2026. szeptember 30.” The passage does not specify how often the table is updated or whether historical observations are revised.

### 19.1.2.4. A bza termelse vrmegye s rgi szerint

https://www.ksh.hu/stadat_files/mez/hu/mez0071.html

- [c3,c4,c5; supporting] Because of a methodological change, from 2020 territorial data are published according to the county location of the area used, rather than the county of the enterprise’s headquarters.
- [c1,c2,c3,c4,c6; supporting] The supplied excerpts do not show year headings, so they do not establish the actual first or latest covered period, frequency, or temporal overlap with drought or environmental datasets.
- [c3,c5,c6; supporting] The table legend states that comparability of data separated by a line is limited.
- [c3,c4,c5; supporting] The territorial classification notes say that the displayed levels follow the classification valid from 1 January 2018; corresponding earlier levels differed (for example, the capital’s former level, county level, and former planning-statistical region/statistical large-region levels).

### 19.1.2.6. Az rpa termelse vrmegye s rgi szerint

https://www.ksh.hu/stadat_files/mez/hu/mez0073.html

- [c1,c3; supporting] The STADAT table listed as 19.1.2.4 is “A búza termelése vármegye és régió szerint” (wheat production by county and region).
- [c1,c3; supporting] The STADAT table listed as 19.1.2.5 is “A kukorica termelése vármegye és régió szerint” (maize production by county and region).

