# What official data sources provide historical wheat and maize yields and drought indicators in Hungary, and at what geographical and historical levels can these datasets be meaningfully compared?

Research stopped: no_useful_action.

## Findings

### STADAT – arable crop tables

- KSH’s STADAT table 19.1.1.18, “Fontosabb szántóföldi növények termésátlaga” (average yield of major arable crops), presents wheat and maize yields by year in kg/hectare. Displayed series begin in 1990; wheat and maize figures are shown for 1990–1997, and the later table passage covers 1998–2026. [1]
  - The supplied passages do not establish the geographical level, the exact latest non-missing observation for each crop, or complete continuity.
  - The substantive yield denominator and crop definitions are not established by the supplied methodology links.
- STADAT table 19.1.1.15, “Fontosabb szántóföldi növények termésmennyisége” (production quantity of major arable crops), reports wheat and maize production in tonnes. Its displayed wheat values cover 2018–2026 and maize values cover 2018–2025; the 2026 maize entry is marked unknown. [2]
  - Production quantity is not yield.
  - The supplied evidence does not establish the table’s first year, geographical level or complete continuity.
  - The legend identifies blue numbers as preliminary; it does not establish that any particular value is blue.
- KSH separately lists table 19.1.1.12 for harvested area, 19.1.1.15 for production quantity and 19.1.1.18 for average yield of major field crops. [2]
  - The listing does not establish the harvested-area table’s units, geographical level, crop-specific coverage or observations.
  - Sown area and harvested area should not be treated as interchangeable denominators without checking the definitions.
- Tables 19.1.1.15 and 19.1.1.18 offer XLSX and CSV downloads and list 30 September 2026 as their last update. The yield page links to methodology and classifications; KSH also documents an unauthenticated API at https://data.ksh.hu/ for current and archived statistical data in machine-readable open formats. [2][1][3]
  - The evidence does not establish update frequency, historical revision practices, the contents of the linked methodology, or API availability of these specific tables.
- The older KSH STADAT table 4.1.21, “A fontosabb szántóföldi növények betakarított területe, összes termése és termésátlaga (1990–)” (harvested area, total production and average yield of major arable crops), includes wheat and maize and labels yield in kg/hectare. [4]
  - The displayed annual yield observations for 1990–2020 are historical.
  - The numeric excerpt does not identify each crop column or geographical level, so it cannot independently establish wheat- or maize-specific observations for every displayed year.

### A búza és a kukorica termelése vármegye és régió szerint – county and regional production

- KSH table 19.1.2.4, “A búza termelése megye és régió szerint” (wheat production by county and region), displays year columns for 2000–2026. Its wheat sections report harvested area in hectares, harvested production in tonnes and yield in kg/hectare. The territorial rows include counties and regions; area and production excerpts also include larger-region and country-total levels. [5]
  - Displayed year columns do not establish that every territorial observation is present or final.
  - The supplied excerpts do not establish substantive crop or yield-denominator definitions.
- The wheat table offers XLSX and CSV downloads and lists 30 September 2026 as its last update. Its legend marks blue numbers as preliminary and says data separated by a line have limited comparability. [5]
  - The supplied passage does not identify which observations are separated by a line or explain the comparability break.
  - Update frequency and revision practice are not established.
- KSH also lists table 19.1.2.5, “A kukorica termelése vármegye és régió szerint” (maize production by county and region). Its Statistical Information Database lists a county-and-region group for major field-crop and other production results from 2009. [6][1][7]
  - The supplied evidence does not establish the maize table’s actual years, units, measures or overlap with the wheat table.
  - The database group’s 2009 start does not establish the coverage of its wheat or maize series.

### Mezőgazdasági statisztikai évkönyv és történeti tanulmány – yearbook and historical study

- A historical chart presents wheat and maize average yields for 1922–1944 on a kg/hectare scale and identifies KSH 2020 as its source. [8]
  - This is historical secondary presentation, not an identified original statistical table.
  - The underlying table identifier, geographical breakdown, access and update practices are not established.
- The 2013 Statistical Yearbook of Agriculture lists tables titled “Production of main crops” and “Production per hectare of agricultural area.” Its economic-accounts table separately reports wheat and spelt and grain maize volume indices for 2011–2013, with the previous year set to 100.0. [9]
  - These are historical references. The contents do not establish crop-specific definitions, units, geography or periods for the two production tables.
  - The volume indices are not stated yield or production-level measures and should not be substituted for yield.
- Farm statistics for 2000, 2003, 2005, 2007, 2010, 2013, 2016, 2020 and 2023 are accessible to researchers through the described microdata arrangements. [10]
  - These are historical collection years, not an established annual series.
  - The passage does not identify crop-specific yield variables, access conditions in detail or comparability with drought indicators.

### Meteorológiai és agrár-környezeti adatok – meteorological and agri-environmental data

- The 2013 Statistical Yearbook of Agriculture lists agri-environmental and meteorological chapters. [9]
  - The contents are historical and do not establish a particular drought indicator, environmental measurement, unit, geographical support or covered series.
  - This is an access lead, not evidence that a usable drought dataset has been examined.
- The supplied evidence does not identify an original drought-indicator or environmental-measurement dataset with established coverage applicable to Hungary. [9][5][10]
  - This is a limitation of the supplied research evidence, not a finding that such datasets do not exist or are unavailable.
  - Indicator definitions, spatial support, frequency, access, update and revision practices therefore remain unestablished.

### Összehasonlíthatóság – comparison and alignment

- County- or region-year wheat yield is a potential comparison unit: table 19.1.2.4 presents annual territorial yields in kg/hectare for displayed years 2000–2026. A comparison would require a drought or environmental series for the same territories and relevant years, or a justified spatial crosswalk and temporal aggregation. [5]
  - No actual crop–environment geographical or temporal overlap is established by the supplied evidence.
  - Territorial boundary consistency, drought reference periods and any growing-season aggregation would need checking against the original metadata.
  - The table’s limited-comparability legend warrants investigation before combining observations across a marked break.
- A corresponding county- or region-year maize comparison is a possible research route, but the listed maize table’s coverage and measures must first be checked; a shared table title and territorial breakdown do not establish overlap with wheat or with a drought series. [2][5]
  - No maize–drought overlap or harmonised dataset is established.
  - No correlation, joined observations or causal relationship is established.

### Combined Drought Indicator (CDI) — Copernicus drought classification

- The Copernicus European Drought Observatory (EDO) provides CDI maps freely through its website. Maps and data have been produced operationally since 2012 and are regularly updated every 10 days. [11]
  - The passage does not establish the exact latest map date, uninterrupted availability of every map, or a complete revision history.
- CDI version 4.1.1 classifies drought and vegetation stress using the Standardized Precipitation Index (SPI), Soil Moisture Index Anomaly and satellite-derived FAPAR anomaly. Its raster maps use WGS84 and have a resolution of about 5 km at the Equator. [11]
  - The CDI is a derived classification, not a crop-yield measurement or a direct field observation.
  - The stated resolution is at the Equator, not a precise Hungarian ground-cell size.
- EDO reported CDI warning conditions in Hungary in mid-March 2026 and alert conditions there in early and mid-June 2026; alert conditions also affected Hungary in mid- and late July and mid-August 2026. [12]
  - These are historical reports before the reference date; they do not establish conditions throughout Hungary or Hungarian coverage for every earlier map.
  - This evidence corrects the earlier broad statement that no original drought-indicator dataset with established applicability to Hungary was identified.
- Each 10-day CDI pixel combines current indicator values with the previous 10-day CDI class and is assigned one of seven classes, including Watch, Warning, Alert, no drought and recovery stages. Watch uses SPI-1 ≤ -2 or SPI-3 ≤ -1; Warning is associated with soil-moisture anomaly ≤ -1, and Alert with FAPAR anomaly ≤ -1, usually alongside precipitation and soil-moisture deficits. [11]
  - These thresholds are indicator thresholds, not yield measurements; the complete classification also depends on its algorithm and prior class.
- CDI's SPI inputs use ERA5 reanalysis precipitation accumulated over 30 days for SPI-1 and 90 days for SPI-3. The 10-day CDI reporting period is therefore different from the precipitation accumulation periods. [11]
  - The supplied metadata do not establish a separately accessible Hungary-specific historical SPI series or its update history.
- CDI applies 10-day crop-presence masks to restrict negative FAPAR anomalies to the growing season and dynamic 10-day snow masks to exclude unreliable soil-moisture and FAPAR anomalies under snow. The crop masks are generic and their growing-season boundaries are fixed from year to year. [11]
  - The masks do not establish crop-specific wheat or maize exposure.
  - Vegetation anomalies can also reflect non-drought stresses, and undetected low clouds can produce erroneous satellite values.
  - Soil moisture is estimated by hydrological simulation rather than measured directly at each pixel.
- The CDI methodology changed with version 4 in June 2024, version 4.1 in February 2026 and version 4.1.1 in July 2026, including changes to snow masking, soil-moisture input, excessive-moisture filtering and the FAPAR satellite source. [11]
  - These releases are historical; the evidence does not establish whether earlier maps were reprocessed or the complete revision history.
- EDO warns that hydrological-model accuracy issues since mid-May 2025 affect interpretation of the soil-moisture anomaly, CDI and Low-Flow Index, especially in the easternmost domain and western Russia; a fix using EFAS version 6.0 was expected in late 2026. [12]
  - The evidence does not establish whether Hungary is affected or whether the expected fix was implemented by the reference date.
- EDO/GDO lists Web Coverage Service access for CDI version 4.1 and other indicators, with GeoTIFF requests in EPSG:4326; if TIME is omitted, the service selects the last available date. It warns that a misconfiguration returns No Data as zero and recommends the EDO-GDO Data Download service instead while the issue is fixed. [13]
  - The warning's resolution status at the reference date is not established.
  - The listed WCS version should not be assumed to be identical to every map produced with version 4.1.1.
- A comparison with the previously described annual KSH crop tables could use post-2012 years as candidate overlap: aggregate the 10-day CDI classes over a justified crop-relevant period and crosswalk raster cells to Hungary or the crop table's territories. [11][12]
  - The evidence establishes CDI production since 2012 and applicability to Hungary in mid-August 2026, not a complete usable Hungarian pixel series for every candidate year.
  - A spatial weighting rule, boundary vintage, treatment of masked or missing cells and temporal summary must be specified; CDI classes and annual yield in kg/hectare are not equivalent measures.
  - The previously described maize territorial table still requires verification before a county- or region-level maize join can be claimed.

### Hungarian Meteorological Data Centre — climate observations

- The Hungarian Meteorological Data Centre directory lists automatic-station products at 10-minute, hourly and daily intervals, national daily averages, daily rain-gauge data, monthly automatic-station data and station metadata. [14]
  - This is an access lead for observations, not an established drought-index series.
  - The supplied directory passage does not establish the variables, units, station coverage, historical start dates or update practices.

### EDO/GDO complementary indicators — precipitation, vegetation and hydrology

- EDO/GDO identifies SPI and the Standardized Precipitation Evapotranspiration Index (SPEI) as complementary drought data. SPI describes the intensity and duration of precipitation deficit or surplus; a three-month accumulation is often used for agricultural drought, while 12- or 24-month accumulations are used for hydrological drought. [12][15]
  - The supplied passages do not establish Hungary-specific historical coverage, spatial support, update frequency or a complete scale for the standalone products.
  - A named accumulation period is not itself a dataset's update frequency.
- The EDO/JRC lists separate FAPAR anomaly and crop-mask datasets. FAPAR is the fraction of incident solar radiation absorbed by vegetation for photosynthesis; its anomaly is satellite-derived. [11]
  - The dataset links are access leads: their standalone historical coverage, units or scale, spatial support, frequency and update practices are not established by the supplied excerpts.
- The JRC Global Drought Observatory's August 2023 report presents a Low-Flow Index ranging from 0, no drought, to 1, very high drought hazard. The index uses daily river discharge simulated by the LISFLOOD hydrological model and compares consecutive low-flow deficits with historical climatological conditions. [15]
  - The mid-August 2023 example is historical; Hungary-specific coverage, spatial support and the historical series are not established.
  - River-flow hazard is a different phenomenon and spatial support from agricultural yield or CDI vegetation stress.
- The same 2023 report describes the Heat and Cold Wave Index using at least three consecutive days of daily minimum and maximum temperatures above the local 90th-percentile threshold for heat or below the 10th-percentile threshold for cold, with thresholds based on the 1991–2020 climatology and GloFAS/ERA5-derived temperatures. [15]
  - The report is historical and does not establish a Hungary-specific historical series or spatial support.
  - This is a temperature-extreme indicator, not a direct drought or crop-yield measure.

### STADAT — KSH statistical tables

- From 2020, territorial agricultural data are published by the county in which the area is used, rather than the county of the enterprise’s headquarters. [5]
  - This methodological change affects comparisons across 2020; the evidence does not establish whether earlier data were recalculated on the new basis.
- The displayed territorial levels follow the classification valid from 1 January 2018; some corresponding earlier levels differed, including those for the capital, counties and former regions. [5]
  - Historical territorial comparisons may require a classification crosswalk; the evidence does not establish one for the crop tables.
- The supplied STADAT crop-table extract does not state its geographical level or the statistical definitions and methodology for its crop measures. [4]
  - This limit applies to the supplied extract and does not negate the separately identified territorial wheat table.
- One table-page legend says that 0 represents a value small enough to round to zero, while “..” means the data are not known. [7]
  - These symbol definitions should not be assumed to apply to every statistical product.
- KSH says it publishes data on its website before international organisations publish the data transmitted to them; those organisations follow their own release calendars and practices. [10]
  - The passage does not establish a crop-specific release or update schedule.

### NUTS and LAU — territorial classifications

- Eurostat’s correspondence table maps NUTS levels to administrative and non-administrative units. Updated on 27 April 2026 and based on NUTS 2027 and LAU 2025, it lists 3 Hungarian NUTS 1 units, 8 NUTS 2 units, 20 NUTS 3 units and 3,155 LAU units. [16]
  - This correspondence is based on the stated classification vintages; it does not by itself establish historical boundaries or a crosswalk for earlier crop data.

### Integrated Farm Statistics — farm-statistics collection

- Integrated Farm Statistics 2023 had no separate release calendar; its releases were covered by the HCSO release calendar. [10]
  - This is a historical statement about the 2023 collection; the current release arrangement is not established.
- For the described Integrated Farm Statistics collection, variables that were not collected, not significant or non-existent are completed with 0. [10]
  - The evidence does not identify whether wheat, maize or drought variables fall into those categories.
  - This convention differs from the rounding-to-zero legend on the identified STADAT page.
- The described Integrated Farm Statistics collection has no national methodology handbook or national methodological papers. [10]
  - The evidence does not establish the availability of other methodological documentation or the collection’s current documentation status.

### Statistical Yearbook of Agriculture

- The yearbook’s symbols distinguish preliminary data (+), revised data (R), unavailable data (“..”) and confidential data protected by data-security barriers (“...”); a marked series break indicates limited comparability. [9]
  - The symbol explanations do not establish which individual crop observations carry those marks.

### European Drought Observatory — drought products

- The EDO document states that it was last updated on 24 July 2026. [11]
  - The document date does not establish the latest available observation or a subsequent update schedule.
- A report generated using Copernicus Emergency Management Service information in 2023 cautioned that its products were under constant development and could change without notice. [15]
  - This is a historical report warning; the evidence does not establish the products’ current version or revision practice.

## Criteria

- **Identify official original statistical products providing historical wheat and maize production and yields in Hungary. Establish publisher, product/table identifier or original link, crop/measure definitions, units, geographical levels, actual first/latest covered periods and continuity, frequency, access and update practices. Distinguish production, harvested area and yield; do not infer unseen series or require downloading every historical observation.**: partial. Missing: The actual first and latest periods, frequency, crop-specific definitions and units for the original tables are not established.; The publisher and original table or link for the 1922–1944 yield chart, and how it relates to later series, are not established.; Table-specific revision and update practices, and continuity across historical changes, remain unestablished.
- **Identify official original datasets providing historical drought indicators and relevant environmental measurements applicable to Hungary. Establish publisher/product identity, what each indicator or measurement means, units or index scale, spatial support, historical coverage, frequency/reference period, access and update practices. Distinguish observations, derived indices and modelled products; record inaccessible data honestly.**: partial. Missing: CDI indicator scales, spatial resolution, Hungary-specific historical coverage and archive contents are not established.; The variables, units, station coverage and historical start dates of the listed Hungarian observations are not established.; The SPI-3 figure establishes a three-month accumulation example, not complete frequency, coverage or access details for SPI or other drought indices.; Revision and version-change practices for CDI and the environmental observation datasets remain unclear.
- **Establish material definitions, units, geographical granularity, historical coverage, frequency, access methods, revision/update practices and methodological qualifications for the identified crop and environmental products from their original tables or metadata. State which details are established and which remain unestablished; a link to an unread dataset is only an access lead.**: partial. Missing: Original crop-table metadata establishing definitions, units, geographic levels, first/latest periods, frequency and revision practices are missing.; Environmental product metadata establishing variables or index scales, spatial support, coverage, frequency and revisions are missing.; The table’s 2026 update date does not establish its regular update schedule or historical revision policy.
- **Determine the evidenced overlapping geographical and temporal coverage at which the identified crop and drought/environmental datasets can meaningfully be compared. Identify compatible units of analysis, aggregation/reference periods and any required crosswalk or harmonisation. Qualify proposed alignment when originals do not establish it. Do not calculate correlations, join unseen data or infer causal relationships.**: partial. Missing: The actual crop-table years and environmental series’ Hungary-specific coverage are needed to establish an overlap.; CDI spatial support and the spatial unit of the crop tables require confirmation before proposing an aggregation or crosswalk.; The temporal reference period of candidate drought indicators and the relevant crop observation period are not established.
- **Identify material differences in definitions, crop/area denominators, spatial resolution/support, temporal reference periods, frequency, methodology, revisions and source vintages that affect comparability. Distinguish directly established comparability from supported qualified inference and unresolved alignment. Do not assume that similarly named measures or shared publisher coverage are equivalent.**: partial. Missing: Crop definitions, area denominators, units and statistical methods are not established from the original tables or metadata.; Environmental index scales, component methods and version-specific changes are not fully established.; The impact of territorial changes on the specific crop series and a valid crosswalk to environmental spatial support remain unresolved.; Product-specific revision and vintage practices are not established.
- **Identify genuine material data gaps and limitations relevant to the original question, distinguishing unavailable, inaccessible, withheld, unprocessed and not-yet-established information. Preserve contrary evidence and source-specific qualifications; do not claim global absence from an unsuccessful search or demand an exhaustive inventory of every product.**: partial. Missing: The status of missing values and unavailable or confidential observations in the original crop tables is not established for the relevant series.; Access status and historical coverage of the underlying environmental datasets for Hungary remain unestablished.; The evidence does not distinguish inaccessible data from metadata not yet examined for the products in question.

## Sources

1. 19.1.1.18. Fontosabb szntfldi nvnyek termstlaga — https://www.ksh.hu/stadat_files/mez/hu/mez0018.html
2. 19.1.1.15. Fontosabb szántóföldi növények termésmennyisége — https://www.ksh.hu/stadat_files/mez/hu/mez0015.html
3. Nagy értékű adatkészletek – Központi Statisztikai Hivatal — https://data.ksh.hu/dokumentacio
4. STADAT – 4.1.21. A fontosabb szántóföldi növények betakarított területe, összes termése és termésátlaga (1990–) — https://www.ksh.hu/docs/hun/xstadat/xstadat_eves/i_omn007a.html
5. 19.1.2.4. A bza termelse vrmegye s rgi szerint — https://www.ksh.hu/stadat_files/mez/hu/mez0071.html
6. 19.1.2.6. Az rpa termelse vrmegye s rgi szerint — https://www.ksh.hu/stadat_files/mez/hu/mez0073.html
7. 19.1.1.12. Fontosabb szntfldi nvnyek betakartott terlete — https://www.ksh.hu/stadat_files/mez/hu/mez0012.html
8. A magyar mezőgazdaság elmúlt száz éve a statisztika tükrében — https://www.ksh.hu/statszemle_archive/all/2020/2020_06/2020_06_719.pdf
9. Mezőgazdasági statisztikai évkönyv, 2013 — https://www.ksh.hu/docs/hun/xftp/idoszaki/evkonyv/mezogazdasagi_evkonyv_2013.pdf
10. Farm structure (ef) — https://ec.europa.eu/eurostat/cache/metadata/EN/ef_simsif23_hu.htm
11. Combined Drought Indicator (CDI) — https://drought.emergency.copernicus.eu/data/factsheets/factsheet_combinedDroughtIndicator_v4.pdf
12. EDO European Drought Observatory — https://joint-research-centre.ec.europa.eu/european-and-global-drought-observatories/current-drought-situation-europe_en
13. WCS Service — https://drought.emergency.copernicus.eu/data/wcs-service
14. Index of /climate/observations_hungary — https://odp.met.hu/climate/observations_hungary/
15. [PDF] Drought in Europe August 2023 — https://drought.emergency.copernicus.eu/data/reports/new/GDO-EDODroughtNews202308_Europe_JRC135032.pdf
16. Correspondence tables - NUTS - Nomenclature of territorial units for statistics - Eurostat — https://ec.europa.eu/eurostat/web/nuts/correspondence-tables

## Searches

- site:ksh.hu/stadat búza kukorica termésátlag termelés betakarított terület megye idősor módszertan (hu)
- Copernicus European Drought Observatory Hungary historical drought indicators CDI soil moisture SPI data coverage methodology (en)
- site:ksh.hu mezőgazdasági statisztikai adatok gabonafélék termésátlag táblák területi adatok adatfrissítés (hu)
- Hungary drought indicators historical data comparison county crop yield spatial temporal alignment official dataset metadata (en)
- KSH STADAT wheat maize yield production harvested area county historical time series definitions units methodology (en)
- HungaroMet aszálymonitoring adatok aszályindex történeti adatsor térbeli felbontás módszertan (hu)
- site:ksh.hu "19.1.2.4" búza termelése vármegye régió módszertan (hu)
- site:drought.emergency.copernicus.eu CDI data metadata version history update methodology download (en)
- site:ksh.hu "19.1.1.12" módszertan mértékegység frissítés (hu)
- site:ec.europa.eu Eurostat NUTS Hungary county regional boundaries historical correspondence agricultural statistics (en)
- site:data.ksh.hu wheat maize table metadata missing confidential revisions coverage (en)
- site:odp.met.hu aszály mérési adatok történeti adatsor felbontás módszertan letöltés (hu)
- site:ksh.hu/stadat "19.1.1.15" mértékegység időszak termelés (hu)
- site:drought.emergency.copernicus.eu CDI v4.1.1 dataset metadata download historical data 10 day (en)
- site:ksh.hu "19.1.1.12" mértékegység időszak módszertan (hu)
- site:ec.europa.eu Hungary NUTS county boundary correspondence historical agricultural statistics (en)
- site:drought.emergency.copernicus.eu CDI v4.1.1 methodology version changes revisions (en)
- site:data.ksh.hu búza kukorica adatok hiányzó bizalmas előzetes revideált idősor (hu)
- site:ksh.hu búza termésátlag betakarított terület módszertan revideált adatok STADAT (hu)
- site:drought.emergency.copernicus.eu CDI v4.1.1 metadata indicator scale download archive Hungary (en)
- site:ksh.hu STADAT búza kukorica termésátlag módszertan mértékegység idősor revízió (hu)
- site:ec.europa.eu/eurostat Hungary NUTS classification historical correspondence county regions (en)
- site:ksh.hu/stadat "19.1.1.18" búza kukorica mértékegység időszak módszertan (hu)
- site:joint-research-centre.ec.europa.eu Combined Drought Indicator CDI data metadata time series revision (en)

## Sources not used

- https://www.nature.com/articles/s41598-022-12799-w: nature.com is not a reviewed publisher
- https://www.knbs.or.ke/wp-content/uploads/2025/10/National-Agriculture-Production-Report-2025.pdf: knbs.or.ke is not a reviewed publisher
- https://www.facebook.com/emlekeztek/posts/a-hungaromet-adatai-alapj%C3%A1n-k%C3%A9sz%C3%BClt-elemz%C3%A9s-szerint-az-idei-ny%C3%A1rhoz-k%C3%B6t%C5%91d%C5%91-asz%C3%A1l/1404590385188199: facebook.com is not a reviewed publisher
- https://pmc.ncbi.nlm.nih.gov/articles/PMC11842580: pmc.ncbi.nlm.nih.gov is not a reviewed publisher
- https://link.springer.com/article/10.1007/s10113-024-02192-w: link.springer.com is not a reviewed publisher
- https://www.earthdata.nasa.gov/data/catalog/sedac-ciesin-sedac-food-cropstat-1900-2017-1.00: earthdata.nasa.gov is not a reviewed publisher
- https://kozter.com/bejegyzes/az-adatok-kimutattak-126-eve-nem-volt-ilyen-sulyos-aszaly-magyarorszagon?ref=unbiasednews_hirtalalo: kozter.com is not a reviewed publisher
- https://nhess.copernicus.org/articles/21/481/2021: nhess.copernicus.org is not a reviewed publisher
- https://www.mdpi.com/2073-4395/16/13/1212: mdpi.com is not a reviewed publisher
- http://www.earthstat.org/: earthstat.org is not a reviewed publisher
- https://www.radio7.hu/hirek/az-elmult-126-ev-legsulyosabb-aszalya-volt-az-idei: radio7.hu is not a reviewed publisher

## Work left

- Passages not yet extracted: 0
- Evidence links not yet verified: 0
