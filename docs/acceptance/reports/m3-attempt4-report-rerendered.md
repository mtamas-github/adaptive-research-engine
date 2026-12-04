# What official data sources provide historical wheat and maize yields and drought indicators in Hungary, and at what geographical and historical levels can these datasets be meaningfully compared?

Research stopped: max_rounds.

## Findings

### Crop production and yields

- The Hungarian Central Statistical Office (KSH) STADAT table 4.1.21, “Harvested area, total production and average yield of the more important field crops (1990–),” includes wheat and maize, with annual values displayed for 1990–2020. [1]
  - The supplied passages do not establish the table’s geographical level, detailed crop definitions or methodology, or its latest complete period.
- STADAT table 4.1.15, “Production and use of main cereals (2015–),” displays maize harvested area in hectares, total harvested production in tonnes and yield in kg/hectare for 2015–2019. [2]
  - The displayed excerpt does not establish a later period.
- KSH’s “Field crops, 2016” bulletin separately reports harvested area, production and yield for wheat and maize. For wheat these were 1,040 thousand hectares, 5,592 thousand tonnes and 5,380 kg/hectare; for maize they were 1,023 thousand hectares, 8,807 thousand tonnes and 8,610 kg/hectare. [3]
  - These are single-year bulletin figures, not evidence of a continuous bulletin series.
- Regional maize products include STADAT 6.4.1.8, “Maize production (2000–),” with a displayed regional table for 2014–2020; KSH also lists table 19.1.2.5, “Maize production by county and region.” [4][5]
  - The cited listing for 19.1.2.5 does not establish its actual coverage, measures or units.
- KSH’s 2023 crop-results publication reports county-level wheat and maize yields; its wheat figure combines Pest county and Budapest. [5]
  - This establishes county results for 2023, not a continuous county series.
- Other access leads are STADAT tables 19.1.1.12, 19.1.1.15 and 19.1.1.18, respectively titled harvested area, production and yield of major field crops, and the Crop Production dissemination database. [5][6]
  - The linked tables’ crop contents, coverage and methods are not established by the supplied passages.
- The STADAT tables address is http://www.ksh.hu/stadat_szn. Table 4.1.21 links to methodology, metadata and the Crop Production database and was last updated on 8 February 2021. [3][6]
  - An observed update date is not an established update schedule.

### Drought and environmental sources

- KSH STADAT table 15.1.1.39, “Areas affected by drought,” offers XLSX and CSV downloads and showed a last update of 19 June 2026. It reports affected area in thousand km² and its share in percent. [7]
  - The page links to methodology and metadata, but the supplied table-page passage does not itself establish the denominator or spatial support.
- The displayed drought observations include 1985, 1990, 1995–1999 and 2000–2025; not every intervening year is shown. An older STADAT product, 5.6.1, identifies the National Directorate General for Water Management as its source and was updated on 27 January 2021. [7][8]
  - Displayed coverage does not establish availability for omitted years or a regular update schedule.
- The drought-affected-area indicator is derived from the Pálfai drought index (PAI), rather than being a direct measurement of crop yield. PAI uses the ratio of April–August mean temperature to weighted October–August precipitation and also accounts for hot days, precipitation-deficit duration, groundwater depth and changing crop water requirements. [9]
  - The supplied description does not specify the full calculation or weighting procedure.
- PAI below 6 °C per 100 mm is classified as drought-free, and PAI above 12 °C per 100 mm as extreme drought. [10]
  - The supplied thresholds do not specify all intermediate classes.
- KSH presents territorial distributions of calculated PAI for 2021 and 2023, sourced to the National Directorate General for Water Management. [11][9]
  - The passages do not establish the spatial resolution, downloadable underlying data or a continuous historical map series.
- KSH lists weather tables 15.1.1.37 for Hungary and Budapest and 15.1.2.12 by observing station; it also lists city weather products 15.9.2.1–15.9.2.11. Its indicator catalogue labels Budapest annual mean temperature, precipitation and numbers of hot and frost days as starting in 1901. [12][10]
  - These are access leads: the cited listings do not establish actual latest periods, units, methods or complete observations.

### Meaningful comparison and harmonisation

- A national year-level comparison is evidenced for 2023: KSH reports national wheat and maize yields and a national drought-affected-area share of 13%. [5][9]
  - This is a comparison of national summary measures, not evidence of a relationship between them.
- A longer year-level comparison is a qualified possibility for 1990 and 1995–2020, where displayed crop years and drought years overlap. [1][7][6]
  - The geographical level of table 4.1.21 must first be confirmed; the supplied evidence does not establish a complete joined series or identical spatial denominators.
- County comparisons are a possible next step using 2023 county crop results and the 2023 PAI distribution, but require the underlying PAI spatial support and a defensible aggregation or spatial crosswalk to county boundaries. [5][9]
  - The map’s resolution and underlying data access are not established; Pest and Budapest are combined in the wheat figure.
- The regional classification changed from 1 January 2018; Budapest and Pest became planning-statistical regions while Central Hungary became exclusively a statistical macroregion. Territorial time series therefore need boundary and code harmonisation; KSH provides territorial-code documentation at http://www.ksh.hu/teruleti_szamjel_menu. [4][13][14]
  - KSH publications already used the new system for 2017 annual data and 2018 intra-year and annual data, so the coding vintage must be checked for each product.
- Harvested area, production and yield are distinct measures; sown area is not a substitute for harvested area. Yield units also need harmonisation when comparing kg/hectare with tonnes/hectare. [3][15][5]
  - Crop-specific definitions and denominators should be checked in the original metadata.
- Annual crop results and the PAI-based annual drought indicator have different reference constructions: PAI combines April–August temperature with weighted October–August precipitation and other factors. Annual drought share can also mask a severe drought in an individual month. [9][10]
  - In 2020 the annual affected-area share was 3% despite a particularly severe April drought; seasonal alignment requires further source-specific checking.

### Vintages and remaining evidence gaps

- KSH marks revised STADAT figures in green. Its international maize production table uses the FAO database, marks data as revised and reports production in thousand tonnes; it should not automatically be treated as the same source vintage or measure as a domestic yield series. [12][16]
  - The displayed international table covers 2010–2019 and was updated on 25 February 2021.
- A KSH sustainable-development publication used information available on 31 October 2022 and directs readers to linked STADAT tables for subsequent updates. [10]
  - Published indicator narratives and later tables can therefore reflect different vintages.
- The supplied excerpts do not establish table 4.1.21’s geographical level or detailed methodology, the drought-share denominator, or the weather products’ full coverage and access details. Linked metadata and listings are leads, not verified contents. [6][7][12][10]
  - These are unresolved details in the supplied evidence, not proof that the data are unavailable.
- A HungaroMet source footnote appears in the supplied material, but the associated dataset or measurement is not identified. [15]
  - No specific HungaroMet historical series can be characterised from that footnote alone.

## Criteria

- **Identify official original statistical products providing historical wheat and maize production and yields in Hungary. Establish publisher, product/table identifier or original link, crop/measure definitions, units, geographical levels, actual first/latest covered periods and continuity, frequency, access and update practices. Distinguish production, harvested area and yield; do not infer unseen series or require downloading every historical observation.**: partial. Missing: The original table links and full metadata or methodological definitions are not supplied.; The wheat and maize products' complete/latest periods, continuity, frequency and update practices are not established; related links are leads, not reviewed data.; Geographical level and crop/area definitions are not established for each series.
- **Identify official original datasets providing historical drought indicators and relevant environmental measurements applicable to Hungary. Establish publisher/product identity, what each indicator or measurement means, units or index scale, spatial support, historical coverage, frequency/reference period, access and update practices. Distinguish observations, derived indices and modelled products; record inaccessible data honestly.**: partial. Missing: The drought-area indicator's method, geographical support and observation/reference period are not given.; PAI's units or index scale, spatial support, full coverage, frequency, publisher/product identity and update practices are not established; only its source attribution for displayed 2021 values and some methodological features are evidenced.; The station weather table's measurements, stations, units, coverage and update practices are not established.; The evidence does not establish which products are observations, derived indices or modelled products, or whether any data are inaccessible.
- **Establish material definitions, units, geographical granularity, historical coverage, frequency, access methods, revision/update practices and methodological qualifications for the identified crop and environmental products from their original tables or metadata. State which details are established and which remain unestablished; a link to an unread dataset is only an access lead.**: partial. Missing: Crop and environmental definitions, geographical granularity and coverage endpoints are incomplete or absent for several products.; Frequency, access methods and revision/update policies are not established apart from the cited international table update and general STADAT notation for revised/unknown values.; The territorial classification change is documented, but product-specific application and any historical crosswalk are not established.; The drought table's missing intervening years are not explained; no inference about missingness or underlying availability is warranted.
- **Determine the evidenced overlapping geographical and temporal coverage at which the identified crop and drought/environmental datasets can meaningfully be compared. Identify compatible units of analysis, aggregation/reference periods and any required crosswalk or harmonisation. Qualify proposed alignment when originals do not establish it. Do not calculate correlations, join unseen data or infer causal relationships.**: partial. Missing: The crop table excerpt's geographical level and the drought-area series' spatial support are not established as compatible.; No matching observations, harmonisation rules, territorial crosswalk or common aggregation/reference period are supplied.; The years shown for each series do not establish complete annual coverage or comparable temporal definitions.
- **Identify material differences in definitions, crop/area denominators, spatial resolution/support, temporal reference periods, frequency, methodology, revisions and source vintages that affect comparability. Distinguish directly established comparability from supported qualified inference and unresolved alignment. Do not assume that similarly named measures or shared publisher coverage are equivalent.**: partial. Missing: No full methodological metadata establishes crop definitions, harvested-area denominators or drought-index construction.; No product-specific territorial crosswalk or evidence that similarly named measures use equivalent definitions is supplied.; Revision history and vintage alignment across crop and environmental products are not established.
- **Identify genuine material data gaps and limitations relevant to the original question, distinguishing unavailable, inaccessible, withheld, unprocessed and not-yet-established information. Preserve contrary evidence and source-specific qualifications; do not claim global absence from an unsuccessful search or demand an exhaustive inventory of every product.**: partial. Missing: No evidence establishes whether missing table years are unavailable, withheld, unprocessed or simply omitted from the excerpt.; The contents of linked databases and metadata remain unreviewed; their existence does not establish series details.; Access failures, data withholding and product-specific update status are not established.

## Sources

1. STADAT – 4.1.21. A fontosabb szántóföldi növények betakarított területe, összes termése és termésátlaga (1990–) — https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn007a.html
2. STADAT – 4.1.15. A fontosabb gabonafélék termesztése és felhasználása (2015–) — https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn001c.html
3. Szántóföldi növények — https://www.ksh.hu/docs/hun/xftp/gyor/szn/szn16.html
4. STADAT – 6.4.1.8. A kukorica termelése (2000–) — https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn013c.html
5. Főbb növénykultúrák terméseredményei, 2023 — https://www.ksh.hu/s/kiadvanyok/fobb-novenykulturak-termeseredmenyei-2023/index.html
6. STADAT – 4.1.21. Harvested area, total production and average yield of main field crops (1990–) — https://www.ksh.hu/docs/eng/xstadat/xstadat_annual/i_omn007a.html
7. 15.1.1.39. Aszállyal érintett területek - KSH — https://www.ksh.hu/stadat_files/kor/hu/kor0039.html
8. STADAT – 5.6.1. Aszállyal érintett területek (1985–) - KSH — https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_uw002.html
9. Aszállyal érintett területek – Fenntartható fejlődés indikátorai - KSH — https://ksh.hu/kiadvanyok/fenntarthato-fejlodes-indikatorai/2024/3-16
10. Aszállyal érintett területek – Fenntartható fejlődési célok - KSH — https://ksh.hu/s/kiadvanyok/fenntarthato-fejlodes-indikatorai-2022/3-16-sdg-2
11. Aszállyal érintett területek – Fenntartható fejlődés indikátorai - KSH — https://ksh.hu/s/kiadvanyok/fenntarthato-fejlodes-indikatorai-2022/3-16
12. 15.1.1.1. Környezet, kommunális ellátás főbb adatai — https://www.ksh.hu/stadat_files/kor/hu/kor0001.html
13. Központi Statisztikai Hivatal — https://www.ksh.hu/stadat_evkozi_6_2
14. Összefoglaló táblák (STADAT) - Idősoros éves, területi adatok - KSH — https://www.ksh.hu/stadat_eves_6_5
15. A fontosabb növények vetésterülete, 2024. június 1. – Központi Statisztikai Hivatal — https://www.ksh.hu/s/kiadvanyok/a-fontosabb-novenyek-vetesterulete-2025-junius-1/
16. STADAT – 7.4.4. A kukorica termésmennyisége (2000–) — https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_int052b.html

## Searches

- site:ksh.hu STADAT búza kukorica termésátlag termésmennyiség betakarított terület idősor vármegye módszertan (hu)
- site:aszalymonitoring.vizugy.hu Magyarország aszálymonitoring adatok állomás térkép idősor index módszertan (hu)
- site:met.hu aszály agrometeorológiai adatok csapadék talajnedvesség történeti adatok HungaroMet (hu)
- KSH termésátlag vármegye éves adat aszálymonitoring időbeli területi összehasonlítás módszertan (hu)
- Hungarian Central Statistical Office STADAT wheat maize yield harvested area production county time series metadata methodology (en)
- Hungary official drought indicator historical data drought monitoring system index spatial resolution archive methodology (en)
- KSH STADAT búza termésmennyiség termésátlag betakarított terület hosszú idősor módszertan (hu)
- KSH STADAT kukorica búza növénytermesztés adatok metaadatok területi bontás frissítés (hu)
- KSH STADAT 6.4.1.8 kukorica 15.1.1.39 aszály közös évek területi bontás (hu)
- KSH kukorica aszállyal érintett terület területi osztályozás 2018 összehasonlíthatóság (hu)
- KSH 15.1.1.39 Aszállyal érintett területek módszertan metainformációk (hu)
- Magyarország hivatalos aszályindikátor környezeti mérési adatok adatbázis módszertan történeti adatok (hu)
- KSH STADAT búza kukorica termésátlag betakarított terület hosszú idősor módszertan mértékegység (hu)
- KSH Tájékoztatási adatbázis növénytermesztés búza kukorica idősor területi bontás frissítés (hu)
- KSH növénytermesztés aszállyal érintett területek területi bontás megye régió idősor (hu)
- KSH STADAT területi osztályozás 2018 előtte utána adatok összehasonlíthatósága (hu)
- aszállyal érintett terület éves adatok 1985 2025 módszertan területi szint (hu)
- KSH 15.1.1.39 aszállyal érintett területek módszertan területi bontás adatok (hu)
- KSH STADAT búza kukorica betakarított terület összes termés termésátlag módszertan metainformációk 4.1.21 (hu)
- KSH STADAT növénytermesztés búza kukorica hosszú idősor legfrissebb év frissítés területi bontás (hu)
- KSH STADAT 4.1.21 crop production harvested area yield metadata frequency territorial level (en)
- KSH STADAT 4.1.21 területi szint éves adatok búza kukorica (hu)
- STADAT aszállyal érintett területek területi bontás éves adat referencia-időszak (hu)
- KSH területi osztályozás 2018 területi adatok összehasonlíthatósága módszertan (hu)

## Sources not used

- https://aszalymonitoring.vizugy.hu/: aszalymonitoring.vizugy.hu is not a reviewed publisher
- https://www.met.hu/ismeret-tar/erdekessegek_tanulmanyok/index.php?id=3261: met.hu is not a reviewed publisher
- https://miklosnemes.github.io/aszaly: miklosnemes.github.io is not a reviewed publisher
- http://repo.aki.gov.hu/4516/1/ZSK_ENG_2024_web.pdf: repo.aki.gov.hu is not a reviewed publisher
- https://gwpo-gwp.org/assets/legacy/globalassets/global/gwp-cee_files/idmp-cee/idmp-drought-monitoring-hungary.pdf: gwpo-gwp.org is not a reviewed publisher
- https://aszalymonitoring.vizugy.hu/index.php?acc=1&view=custommap: aszalymonitoring.vizugy.hu is not a reviewed publisher
- https://www.met.hu/idojaras/agrometeorologia/elemzes/index.php?id=6964&m=2: met.hu is not a reviewed publisher
- https://vizeink.hu/wp-content/uploads/2021/04/Aszaly_VGT3_2021.pdf: vizeink.hu is not a reviewed publisher
- https://www.sciencedirect.com/science/article/pii/S0308521X15300329: sciencedirect.com is not a reviewed publisher
- https://gwpo-gwp.org/cee/archive/supporting-drought-management-in-hungary-with-a-new-operational-system: gwpo-gwp.org is not a reviewed publisher
- https://aszalymonitoring.vizugy.hu/index.php?view=custommap: aszalymonitoring.vizugy.hu is not a reviewed publisher
- https://www.met.hu/idojaras/agrometeorologia/aszalyinfo/index.php: met.hu is not a reviewed publisher
- https://real.mtak.hu/72571/1/isprs_2017_real.pdf: real.mtak.hu is not a reviewed publisher
- https://www.interregeurope.eu/good-practices/drought-preparedness-system-of-westtransdanubian-water-directorate-based-on-hu-drought-index: interregeurope.eu is not a reviewed publisher
- https://aszalymonitoring.vizugy.hu/index.php?view=info: aszalymonitoring.vizugy.hu is not a reviewed publisher
- https://www.met.hu/idojaras/agrometeorologia/csapadek/index.php: met.hu is not a reviewed publisher
- http://www.levego.hu/tanacsado-iroda/kornyezeti-adatok: levego.hu is not a reviewed publisher
- https://agraragazat.hu/hir/mezogazdasag-termelekenyseg-arnyekaban-gyengul: agraragazat.hu is not a reviewed publisher
- https://mezohir.hu/2022/02/22/agrar-fobb-novenykulturak-termeseredmenyei-mezogazdasag: mezohir.hu is not a reviewed publisher
- https://www.oeconomus.hu/oecofocus/aszaly-es-hokupola-utan-igy-teljesitett-a-magyar-mezogazdasag: oeconomus.hu is not a reviewed publisher
- https://agraragazat.hu/hir/ksh-a-novenytermesztes-javitotta-a-mezogazdasag-eredmenyet: agraragazat.hu is not a reviewed publisher
- https://real.mtak.hu/195191/1/ts630402.pdf: real.mtak.hu is not a reviewed publisher
- https://real.mtak.hu/109475/1/2020_06_719.pdf: real.mtak.hu is not a reviewed publisher

## Work left

- Passages not yet extracted: 0
- Evidence links not yet verified: 0
