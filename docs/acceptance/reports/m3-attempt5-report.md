# What official data sources provide historical wheat and maize yields and drought indicators in Hungary, and at what geographical and historical levels can these datasets be meaningfully compared?

Research stopped: resource_limit.

## Findings

### STADAT — KSH agricultural tables

- Hungary’s statistical office, KSH, lists separate STADAT tables for harvested area of important field crops (19.1.1.12), production quantity (19.1.1.15), and average yield (19.1.1.18). Table 19.1.1.15, “Fontosabb szántóföldi növények termésmennyisége” (production quantity of important field crops), reports tonnes and offers XLSX and CSV downloads. [1]
  - The supplied listing does not establish the crop contents, geographical level, periods, continuity, yield unit or area denominator of each table.
  - Production quantity, harvested area and average yield are distinct measures.
- KSH also lists table 19.1.2.4, “A búza termelése vármegye és régió szerint” (wheat production by county and region), and 19.1.2.5, “A kukorica termelése vármegye és régió szerint” (maize production by county and region). [1]
  - Their headings establish a geographic breakdown and crop subject, but not their covered years, units, crop definitions or whether they contain yields.
- Table 19.1.1.15 was listed as last updated on 30 September 2026. The table page offers methodology and classification links; KSH’s API provides unauthenticated access to current and archived statistical data in open, machine-readable formats at https://data.ksh.hu/. [2][1][3]
  - The update frequency, historical revision practice and API availability of these particular crop series are not established.
- An unidentified annual table fragment has wheat and maize headings and entries for 1990–1999; another displayed annual-table passage continues through 2025 and includes a 2026 row. [2][4]
  - The fragments do not establish that these are the same table, its publisher, geography, measure or units, or that the 2026 row contains an observation.
  - They cannot establish a continuous historical yield series.
- A 2024 agricultural report states that maize was harvested from 883 thousand hectares and production was 5.3 million tonnes; these were respectively 15% higher and 15% lower than in 2023. Wheat harvested area and production quantity were respectively 12% and 11% lower than in 2023. [5]
  - These are historical production and area figures, not reported yield observations; the wheat passage gives no absolute area or production quantity.
  - The extracts do not establish a continuous series or the detailed crop definitions.

### Statisztikai információs adatbázis — Statistical Information Database

- KSH lists “Fontosabb szántóföldi növények és zöldségfélék, valamint a gyep és a nád terméseredményei, 2009-től” (results for major field crops and vegetables, grassland and reed, from 2009) under data by county and region. [2][1]
  - The listing is an access lead: it does not establish that wheat and maize yields are present, the latest year, annual continuity, units or denominator.
- Farm-statistics microdata for 2000, 2003, 2005, 2007, 2010, 2013, 2016, 2020 and 2023 are accessible to researchers through the described microdata arrangements. [6]
  - These are discrete historical collection years, not an established annual yield series; crop-specific yield variables and compatibility with drought data are not established.

### European Drought Observatory — Combined Drought Indicator

- Copernicus EDO’s Combined Drought Indicator (CDI) monitors drought and vegetation and crop stress across Europe. Operational maps and data are described as available from 2012 to the present, freely through EDO, with updates every 10 days. [7]
  - The exact latest available map and uninterrupted availability for every 10-day period are not established.
  - The evidence describes operational coverage, not a separately verified Hungary-specific download.
- CDI maps are WGS84 rasters with a stated resolution of around 5 km at the Equator and a bounding box from longitude −25 to 51 and latitude 22 to 72. Each pixel is assigned one of seven classes using current indicators and its class in the preceding 10-day period. [7]
  - The bounding box and nominal pixel resolution do not establish the availability or validity of every Hungarian pixel.
  - Raster pixels are not administrative units or crop-yield measurements.
- CDI combines precipitation, soil-moisture and vegetation anomalies. Its ERA5-based Standardized Precipitation Index inputs use 30-day SPI-1 and 90-day SPI-3 accumulation periods. Watch is associated with SPI-1 ≤ −2 or SPI-3 ≤ −1, Warning with soil-moisture anomaly ≤ −1, and Alert with FAPAR anomaly ≤ −1, usually alongside precipitation and soil-moisture deficits. [7]
  - These are index thresholds and classes, not physical yield units.
  - The supplied input descriptions do not establish independent input-series coverage, access or all index scales.
- The soil-moisture input is estimated by hydrological simulation, while FAPAR anomalies are satellite-derived and concern vegetation’s absorption of solar radiation. Negative FAPAR anomalies in crop-mask cells are excluded outside the growing season; snow masks exclude soil-moisture and FAPAR anomalies when snow is detected. [7]
  - The crop masks use fixed, generic growing-season dates rather than annually varying dates.
  - Low clouds can introduce errors, and vegetation anomalies can also reflect disease, pests, hail or flooding; an Alert is not uniquely attributable to drought.
  - Independent FAPAR and crop-mask dataset links do not by themselves establish their historical coverage, units or update practices.
- CDI version 3 was released in March 2023; version 4 in June 2024 added dynamic snow masks and an EFAS version 5 soil-moisture input. Version 4.1 in February 2026 filtered extreme FAPAR anomalies associated with excess moisture, and version 4.1.1 in July 2026 accounted for a satellite-source transition. [7]
  - The full change history, whether older maps were reprocessed, and historical revision practices are not established.
  - Versions and source vintages should be recorded when comparing periods.
- The EDO/GDO service lists WCS access for CDI v4.1 and other products, including short- and long-term SPI ERA5. Its GetCoverage examples request GeoTIFF in EPSG:4326; without a TIME parameter, the last available date is selected. [8]
  - The listed WCS version is v4.1, whereas the CDI factsheet describes v4.1.1; equivalence of their vintages is not established.
  - Example request dates in 2026 do not establish complete historical availability.
- The service warns that a WCS misconfiguration returns No Data as zero and recommends the EDO-GDO Data Download service instead while the issue is fixed. [8]
  - The warning’s current resolution status is not established; zero must not automatically be treated as a valid observation.

### Hungarian Meteorological Data Centre — observation directory

- The directory lists automatic-station measurements at 10-minute, hourly, daily and monthly intervals, national daily averages, daily rain-gauge data and station metadata. [9]
  - These are environmental observation leads, not an identified drought index.
  - The excerpt does not establish variables, units, station coverage, historical start dates or update practices.

### Global Drought Observatory — 2023 report and indicator leads

- The JRC Copernicus report “Drought in Europe – August 2023” identifies GDO/EDO data up to 20 August 2023 and presents soil-moisture and satellite FAPAR anomalies for mid-August and April–July 2023. [10]
  - This is a historical report, not evidence of a continuous Hungary-specific series; spatial support, historical coverage and units are not established by these passages.
  - The soil-moisture anomaly concerns deviations in root-zone water content; FAPAR concerns vegetation photosynthetic activity.
- The report’s Low-Flow Index ranges from 0, no drought, to 1, very high drought hazard, and is based on daily river discharge simulated by the LISFLOOD hydrological model. The report depicts it for mid-August 2023. [10]
  - This is a model-based hydrological indicator, not a field observation or crop yield.
  - Hungary-specific coverage, spatial support and historical availability are not established.
- The Heat and Cold Wave Index uses at least three consecutive days of daily minimum and maximum temperatures above the local 90th-percentile heat threshold or below the 10th-percentile cold threshold, based on GloFAS/ERA5 temperatures and a 1991–2020 baseline. The report shows heatwave duration in days as computed on 21 August 2023. [10]
  - Hungary-specific historical coverage and spatial support are not established.
  - Heatwave duration is a relevant environmental measure, not itself a drought or yield series.
- The report also describes an eight-week September–October 2023 river-flow anomaly forecast based on LISFLOOD simulations driven by 51 ECMWF SEAS5 ensemble members; high and low thresholds use the 90th and 10th percentiles of a 1991–2019 model climatology. [10]
  - This historical forecast is not an observed drought series.
  - Its basin-based regions are not established as compatible with Hungarian crop geographies.

### Geographical and historical comparison

- A possible comparison is the reported 2024 maize production and harvested area against CDI conditions in the same year: 2024 falls within CDI’s stated operational period from 2012. Annual crop outcomes would need a defined aggregation of the 10-day CDI classes over a relevant period and geography. [7][5]
  - This is a proposed alignment, not a verified join: the supplied evidence does not establish the matching crop geography, actual Hungarian CDI pixels or completeness of the 2024 maps.
  - The reported maize figures do not establish an observed yield series; no correlation or causal relationship follows.
- If the county or regional crop tables are verified to contain suitable observations for years from 2012, CDI raster classes could be spatially aggregated to matching territories and temporally summarized for comparison; the database group listed from 2009 alone does not establish that overlap. [7][2][1]
  - Actual crop-table years, measures, denominators and boundaries must first be checked.
  - A raster-to-territory method and weighting scheme are needed; generic CDI crop masks do not establish wheat- or maize-specific exposure.
- Territorial notes state that displayed classification levels follow the classification valid from 1 January 2018, and that from 2020 territorial agricultural data are assigned by the county where land is used rather than by the enterprise’s headquarters. [11]
  - Earlier territorial levels differed, and the 2020 assignment change can affect comparisons across the break.
  - A historical boundary and methodology crosswalk is needed before treating the series as geographically consistent.
- Eurostat’s correspondence table, updated 27 April 2026 and based on NUTS 2027 and LAU 2025, lists Hungary as having 3 NUTS 1, 8 NUTS 2, 20 NUTS 3 and 3,155 local administrative units. [12]
  - This is a potential crosswalk aid, not proof that those units match the historical KSH crop boundaries or CDI pixels.
  - The NUTS 2027 classification is a future-vintage reference relative to 4 December 2026.
- Table symbols also matter: the KSH table legend uses “..” for unknown data, zero for a value so small it rounds to zero, and blue for preliminary data; a line indicates limited comparability. [4][11]
  - The supplied text does not identify which observations are preliminary or where any break occurs.
  - These table-specific conventions must not be confused with the WCS No Data-as-zero warning.

## Criteria

- **Identify official original statistical products providing historical wheat and maize production and yields in Hungary. Establish publisher, product/table identifier or original link, crop/measure definitions, units, geographical levels, actual first/latest covered periods and continuity, frequency, access and update practices. Distinguish production, harvested area and yield; do not infer unseen series or require downloading every historical observation.**: partial. Missing: The tables’ original metadata do not establish units, crop and measure definitions, or the first and latest periods covered.; Update frequency, historical revision practice, and continuity are not established; county/region classification changes are noted but not crosswalked for the series.
- **Identify official original datasets providing historical drought indicators and relevant environmental measurements applicable to Hungary. Establish publisher/product identity, what each indicator or measurement means, units or index scale, spatial support, historical coverage, frequency/reference period, access and update practices. Distinguish observations, derived indices and modelled products; record inaccessible data honestly.**: partial. Missing: The CDI component scales, full spatial and temporal metadata, access details for underlying data, and product revision history are not established.; The observation products’ specific measurements, units, station coverage, historical periods, access restrictions, and update practices remain unspecified; applicability to Hungary is not documented in detail.
- **Establish material definitions, units, geographical granularity, historical coverage, frequency, access methods, revision/update practices and methodological qualifications for the identified crop and environmental products from their original tables or metadata. State which details are established and which remain unestablished; a link to an unread dataset is only an access lead.**: partial. Missing: Crop-table metadata are needed for units, definitions, coverage, frequency, and historical revisions.; Environmental product metadata are needed for component scales, full reference periods, historical coverage, revisions, and access to the underlying data.; The supplied evidence does not establish how the table’s classifications or geographic levels change across the full series.
- **Determine the evidenced overlapping geographical and temporal coverage at which the identified crop and drought/environmental datasets can meaningfully be compared. Identify compatible units of analysis, aggregation/reference periods and any required crosswalk or harmonisation. Qualify proposed alignment when originals do not establish it. Do not calculate correlations, join unseen data or infer causal relationships.**: partial. Missing: Actual first/latest periods for the crop tables and environmental series are needed to establish overlap.; A documented spatial crosswalk or aggregation method is needed to relate CDI grid cells to KSH county/region statistics, including historical boundary changes.; Compatible temporal reference periods and any required aggregation of 10-day CDI data to crop-year periods are not established.
- **Identify material differences in definitions, crop/area denominators, spatial resolution/support, temporal reference periods, frequency, methodology, revisions and source vintages that affect comparability. Distinguish directly established comparability from supported qualified inference and unresolved alignment. Do not assume that similarly named measures or shared publisher coverage are equivalent.**: partial. Missing: Crop table definitions, yield denominators, units, and revision history are missing, as are the CDI component scales and full methodology/vintage history.; No evidence establishes a geographic crosswalk or temporal harmonisation between crop statistics and CDI products.; The relationship of earlier and current territorial classifications to the crop series is not established.
- **Identify genuine material data gaps and limitations relevant to the original question, distinguishing unavailable, inaccessible, withheld, unprocessed and not-yet-established information. Preserve contrary evidence and source-specific qualifications; do not claim global absence from an unsuccessful search or demand an exhaustive inventory of every product.**: partial. Missing: It is not established which crop-series observations are missing, confidential, preliminary, or revised, or whether specific requested historical data are inaccessible or withheld.; The environmental dataset access and coverage limitations for Hungary are not established beyond the stated CDI availability summary.; The supplied excerpts do not distinguish unprocessed information from information absent from the source products.

## Sources

1. 19.1.1.15. Fontosabb szntfldi nvnyek termsmennyisge — https://www.ksh.hu/stadat_files/mez/hu/mez0015.html
2. 19.1.1.18. Fontosabb szntfldi nvnyek termstlaga — https://www.ksh.hu/stadat_files/mez/hu/mez0018.html
3. Nagy értékű adatkészletek – Központi Statisztikai Hivatal — https://data.ksh.hu/dokumentacio
4. 19.1.1.12. Fontosabb szntfldi nvnyek betakartott terlete — https://www.ksh.hu/stadat_files/mez/hu/mez0012.html
5. A hazai mezőgazdaság teljesítménye 2024-ben (Mezőgazdasági számlarendszer, 2024) – Központi Statisztikai Hivatal — https://www.ksh.hu/s/kiadvanyok/a-hazai-mezogazdasag-teljesitmenye-2024-ben-mezogazdasagi-szamlarendszer-2024/index.html
6. Farm structure (ef) — https://ec.europa.eu/eurostat/cache/metadata/EN/ef_simsif23_hu.htm
7. Combined Drought Indicator (CDI) — https://drought.emergency.copernicus.eu/data/factsheets/factsheet_combinedDroughtIndicator_v4.pdf
8. WCS Service — https://drought.emergency.copernicus.eu/data/wcs-service
9. Index of /climate/observations_hungary — https://odp.met.hu/climate/observations_hungary/
10. [PDF] Drought in Europe August 2023 — https://drought.emergency.copernicus.eu/data/reports/new/GDO-EDODroughtNews202308_Europe_JRC135032.pdf
11. 19.1.2.4. A bza termelse vrmegye s rgi szerint — https://www.ksh.hu/stadat_files/mez/hu/mez0071.html
12. Correspondence tables - NUTS - Nomenclature of territorial units for statistics - Eurostat — https://ec.europa.eu/eurostat/web/nuts/correspondence-tables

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

- Passages not yet extracted: 15
- Evidence links not yet verified: 107
