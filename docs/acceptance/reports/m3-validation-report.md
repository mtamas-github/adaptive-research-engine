# What official data sources provide historical wheat and maize yields and drought indicators in Hungary, and at what geographical and historical levels can these datasets be meaningfully compared?

Research stopped: no_useful_action.

## Answer

- KSH STADAT table 19.1.1.18 provides annual wheat and maize average yields in kg/hectare: both crops are shown for 1990–2025, with wheat also shown for 2026 and maize marked unknown. Related tables provide production in tonnes and harvested area in thousand hectares. [1][2][3]
  - The supplied crop rows do not establish their geographical level or table-wide first and latest observation years.
- For wheat, KSH table 19.1.2.4 provides yields in kg/hectare, harvested area in hectares and production in tonnes, with columns for 2000–2026 and territorial rows including counties, regions and the country total. [4]
  - Completeness for every territory and year is not established.
  - The cited county-and-region maize table listing does not establish whether that table contains yields.
- The Copernicus European Drought Observatory provides the derived CDI as free 10-day raster maps from 2012 to present, on a 1/24-degree grid. Its drought classes combine precipitation, soil-moisture and vegetation anomalies, and EDO reported CDI conditions in Hungary in 2026. [5][6]
  - The exact latest archive date and Hungarian pixel availability in every historical period are not established.
  - CDI is not a county-level yield or direct precipitation measurement.
- The candidate shared historical window for both crops is 2012–2025; wheat can potentially be compared at county, regional or country-year level with aggregated CDI pixels from 2012 onward. [5][1][4]
  - A matched series requires confirming Hungarian raster coverage and crop geography, harmonising territorial boundaries, and choosing spatial and seasonal aggregation rules.
  - The cited listing does not establish a subnational maize yield series, and no causation is established.

### Official crop and environmental data: evidenced comparison

| Product and publisher | Measure and unit | Geography and frequency | Evidenced period and access | Sources |
|---|---|---|---|---|
| KSH STADAT 19.1.1.18, average yields | Wheat and maize yield, kg/hectare | Crop-row geography not established; annual | Both crops 1990–2025; 2026 wheat shown, maize unknown; XLSX and CSV; page updated 30 September 2026 | [1][3] |
| KSH STADAT 19.1.1.15 and 19.1.1.12 | Production in tonnes; harvested area in thousand hectares | Crop-row geography not established; annual | Production rows 1990–2017; area rows 1990–2025, 2026 maize unknown; XLSX and CSV; pages updated 30 September 2026 | [2][3] |
| KSH STADAT 19.1.2.4, wheat by county and region | Harvested area, hectares; production, tonnes; yield, kg/hectare | Country, counties and regions among displayed units; annual columns | Columns 2000–2026; online table; completeness for every unit not established | [4] |
| KSH STADAT 19.1.2.5, maize by county and region | Not established | County and region in listing; frequency not established | Coverage and table access details not established | [3] |
| Copernicus EDO Combined Drought Indicator | Derived categorical drought and recovery classes | WGS84 raster, 1/24 degree; 10-day maps; Hungarian conditions reported | 2012 to present; regularly updated every 10 days; free EDO website access | [5][6] |
| EDO/GDO standalone SPI and SPEI | Complementary drought indices; units and scales not established | Hungarian spatial support and frequency not established | Historical coverage and update practice not established; observatories identify them as available | [6] |
| ODP Meteorological Data Repository, Hungary observations | Variables and units not established | Station folders at 10-minute, hourly, daily and monthly frequencies; nationwide daily averages and daily precipitation-gauge folders | Observation history not established; repository directory listing | [7] |

## Findings

### STADAT: Fontosabb szántóföldi növények — important arable crops

- KSH table 19.1.1.18 gives annual average wheat and maize yields in kg/hectare. The supplied rows show both crops continuously from 1990 through 2025; in 2026 wheat is 4,380 kg/hectare and maize is shown as unknown. The table offers XLSX and CSV links and was last updated on 30 September 2026. [1]
  - The supplied crop rows do not establish their geographical level or the table-wide first and latest observation periods.
  - Unknown is not the same as zero. The legend identifies blue figures as preliminary, but the cited passages do not establish which particular observations are preliminary.
  - The update date does not establish a revision schedule.
- Table 19.1.1.15 gives annual wheat and maize production quantities in tonnes, with supplied rows covering 1990–2017. Table 19.1.1.12 gives annual harvested area in thousand hectares, with both crops shown for 1990–2025 and the 2026 maize value marked unknown. Both pages offer XLSX and CSV links and report an update on 30 September 2026. [2][3]
  - The production rows cited end in 2017, a historical period; this does not establish that the table ends then.
  - The passages do not establish table-wide first and latest periods, the geographical level of the crop rows, or a revision schedule.
  - Production quantity, harvested area and yield are distinct measures; the evidence does not specify all yield-denominator rules.
- KSH also lists a data circle for major field-crop and vegetable results marked from 2009, and publications for 2019 and 2020. [4]
  - These are historical product leads; the cited listing does not establish their crop values, geographical detail or continuity through the reference date.

### A búza termelése megye és régió szerint — wheat production by county and region

- KSH STADAT table 19.1.2.4 contains wheat harvested area in hectares, harvested total production in tonnes, and average yield in kg/hectare. Its displayed year columns run from 2000 through 2026; the supplied yield rows include counties, regions, larger regions and the country total. [4]
  - The displayed headings and rows do not establish that every year is complete and continuous for every territorial unit.
  - The section label must be checked: a production-titled table can also display area and yield sections.
  - The original table is at https://www.ksh.hu/stadat_files/mez/hu/mez0071.html.
- The wheat category includes durum wheat and spelt. Territorial classifications changed effective 1 January 2018, and the table warns that data separated by a line have limited comparability; blue figures are preliminary. [4]
  - A cross-period territorial comparison needs the relevant classification and boundary definitions; the cited footnotes alone do not provide a complete crosswalk.
  - The passages do not establish the meaning of the 2020 marker or a revision schedule.
- KSH lists table 19.1.2.5 as maize production by county and region. [3]
  - The listing does not establish its measures, units, periods, frequency or whether it contains yields; it is an access lead rather than evidence of a usable county-level maize yield series.

### Combined Drought Indicator — combined drought indicator

- The Copernicus European Drought Observatory’s CDI is a derived indicator of drought and vegetation or crop stress. It combines precipitation, soil-moisture and vegetation anomalies; maps are available from 2012 to present, updated every 10 days and freely accessible to end users through the observatory. [5]
  - The factsheet reports operational production since 2012 but does not establish the exact latest map date or completeness of the archive as of the reference date.
  - CDI is a derived class, not a direct yield or precipitation observation.
- CDI maps use WGS84, EPSG:4326, on a 1/24-degree grid, approximately 5 km at the Equator. The stated bounding box is −25 to 51 degrees longitude and 22 to 72 degrees latitude. The observatory reported CDI Alert conditions in Hungary in mid-June and mid-July 2026. [5][6]
  - These Hungarian snapshots are historical, and do not by themselves establish Hungarian pixel availability for every map since 2012.
  - The raster is not an established county-level product and its degree-sized pixels do not imply a uniform 5 km ground resolution everywhere.
- Each pixel’s CDI class uses SPI, soil-moisture anomaly and FAPAR anomaly at a 10-day period and the preceding period’s class. Seven classes range from No drought through Watch, Warning and Alert to three recovery states. Watch uses SPI-1 ≤ −2 or SPI-3 ≤ −1; Warning uses soil-moisture anomaly ≤ −1; Alert uses FAPAR anomaly ≤ −1, usually alongside precipitation and soil-moisture deficits. [5]
  - The classes are categorical and state-dependent; the cited passage does not establish physical units for the component indices.
  - Class thresholds do not make CDI equivalent to a crop yield or a single meteorological measurement.
- The CDI precipitation component uses 30-day SPI-1 and 90-day SPI-3 calculated from ERA5 reanalysis precipitation. Its soil-moisture index represents soil water and is produced by the JRC LISFLOOD hydrological model using EFAS version 5.0, operationally released on 20 September 2023. FAPAR anomalies are satellite-derived. [5]
  - The supplied passages do not establish the separate component products’ full historical coverage, spatial support or physical units.
  - These components mix reanalysis, modelled and satellite-derived information rather than constituting a single direct observation series.
- CDI uses 10-day snow and crop masks: snow-covered pixels exclude soil-moisture and FAPAR anomalies, while crop masks restrict negative FAPAR assessment in crop fields to the growing season. Crop-mask growing-season dates are fixed from year to year; vegetation anomalies can also reflect pests, disease, hail or flooding. [5]
  - The generic crop mask does not establish a wheat- or maize-specific exposure measure.
  - Clouds can impair satellite FAPAR estimates, and simulated soil moisture is less reliable in snow-cover areas, especially where the snow season is long.
- CDI version 4 was released in June 2024, version 4.1 in February 2026 and version 4.1.1 in July 2026. Changes included a new soil-moisture input and snow mask, filtering excessive-moisture FAPAR anomalies, and accounting for a satellite-source transition. [5]
  - Comparisons across data vintages require checking whether historical maps were reprocessed consistently; the cited evidence does not establish that.
- EDO cautioned that, since mid-May 2025, model-output accuracy issues in the easternmost domain, especially western Russia, affect interpretation of soil-moisture anomaly, CDI and the Low-Flow Index. An EFAS v6.0-based fix was expected in the next update in late 2026. [6]
  - The warning does not establish a Hungary-specific accuracy problem.
  - The evidence records an expected fix, not confirmation that it was implemented by the reference date.

### SPI, SPEI and ODP — complementary drought and meteorological data

- EDO and the Global Drought Observatory identify the Standardized Precipitation Index and Standardized Precipitation Evapotranspiration Index as complementary drought data. The CDI factsheet also links to separate SPI, soil-moisture anomaly and FAPAR anomaly materials. [6][5]
  - These references are access leads: the cited passages do not establish the standalone products’ Hungarian coverage, historical periods, frequency, units or update practices.
  - The CDI component details established elsewhere should not be assumed to describe every standalone SPI or SPEI product.
- The ODP Meteorological Data Repository lists Hungary observation folders for automatic-station data at 10-minute, hourly, daily and monthly frequencies, nationwide daily averages, daily precipitation gauges and station metadata. Folder modification dates shown range from 1 February 2022 to 4 December 2026. [7]
  - The listing is an access lead; it does not establish variables, units, observation history, publisher identity or whether measurements are drought indicators.
  - Folder modification dates are not observation-coverage dates.

### Comparability — spatial and historical alignment

- A candidate overlap is 2012–2025 for annual wheat and maize yield rows and the 10-day CDI archive; 2026 also has a wheat yield, but the maize yield is unknown. CDI was reported for Hungary in 2026. [5][1][6]
  - The 2012–2025 overlap is a candidate, not a demonstrated matched Hungarian series: crop-row geography and year-by-year Hungarian CDI pixel availability are not established by these passages.
  - The evidence does not establish whether 2026 is the last crop observation year or whether every CDI period is available.
- For wheat, county, region or country-year comparisons are plausible from 2012 onward using table 19.1.2.4 and CDI pixels, but would require assigning pixels to consistent territorial boundaries and summarising 10-day drought classes over a defined season or year. [5][4]
  - No official county CDI series, spatial weighting rule, crop-specific mask or agreed temporal aggregation is established.
  - Territorial changes effective 1 January 2018 and the table’s limited-comparability warning must be addressed.
  - The resulting summaries would not be directly equivalent to annual kg/hectare yields and would not establish causation.
- The cited county-and-region maize table listing does not establish a maize yield series, so the same subnational yield comparison cannot yet be specified for maize from that listing. [3]
  - This is a limit of the cited listing, not a claim that such data do not exist elsewhere.

## Criteria

- **Identify official original statistical products providing historical wheat and maize production and yields in Hungary. Establish publisher, product/table identifier or original link, crop/measure definitions, units, geographical levels, actual first/latest covered periods and continuity, frequency, access and update practices. Distinguish production, harvested area and yield; do not infer unseen series or require downloading every historical observation.**: partial. Missing: Publisher and product identities are established, but original links for all tables and complete access details are not established by the supplied evidence.; The supplied observation spans do not establish each table's actual first and latest covered periods, continuous coverage, or full crop and geographical coverage.; Update timing is reported for some tables, but frequency of publication, revision practices, and update procedures are not established by the supplied evidence.
- **Identify official original datasets providing historical drought indicators and relevant environmental measurements applicable to Hungary. Establish publisher/product identity, what each indicator or measurement means, units or index scale, spatial support, historical coverage, frequency/reference period, access and update practices. Distinguish observations, derived indices and modelled products; record inaccessible data honestly.**: partial. Missing: For SPI/SPEI and the ODP observations, specific definitions, units or scales, spatial support, historical coverage, frequency, reference periods, access details and update practices remain unestablished by the supplied evidence.; The detailed coverage, units, spatial support and update practices of the linked FAPAR, crop-mask and other soil-moisture products remain unestablished by the supplied evidence.; The supplied CDI evidence gives key product characteristics but does not establish all input-specific historical coverage, scales, or Hungary-specific values.
- **Establish material definitions, units, geographical granularity, historical coverage, frequency, access methods, revision/update practices and methodological qualifications for the identified crop and environmental products from their original tables or metadata. State which details are established and which remain unestablished; a link to an unread dataset is only an access lead.**: partial. Missing: Full crop-table definitions, geographical coverage, continuity, revision practices and publication frequency are not established by the supplied evidence.; Metadata for SPI/SPEI and the listed ODP measurements, and full scale and historical-coverage details for CDI components, are not established by the supplied evidence.; The meaning of the 2020 marker in the territorial crop passage is not established by the supplied evidence.
- **Determine the evidenced overlapping geographical and temporal coverage at which the identified crop and drought/environmental datasets can meaningfully be compared. Identify compatible units of analysis, aggregation/reference periods and any required crosswalk or harmonisation. Qualify proposed alignment when originals do not establish it. Do not calculate correlations, join unseen data or infer causal relationships.**: partial. Missing: The evidence does not establish the full overlapping years for each relevant crop series and the CDI archive, or completeness of observations for all units.; No spatial crosswalk, crop-season aggregation rule, or method for aggregating raster CDI to KSH territorial units is established by the supplied evidence.; Compatible territorial products for maize and consistent crop-specific units and periods are not fully established.
- **Identify material differences in definitions, crop/area denominators, spatial resolution/support, temporal reference periods, frequency, methodology, revisions and source vintages that affect comparability. Distinguish directly established comparability from supported qualified inference and unresolved alignment. Do not assume that similarly named measures or shared publisher coverage are equivalent.**: partial. Missing: The supplied evidence does not establish all crop-table denominator definitions, revision history, or the exact impact of the marked territorial-series break and 2020 marker.; No direct validation of equivalent spatial or temporal supports between KSH crop measures and CDI is established by the supplied evidence.; The documented CDI model cautions focus on some regions, especially western Russia; Hungary-specific measurement accuracy or bias is not established by the supplied evidence.
- **Identify genuine material data gaps and limitations relevant to the original question, distinguishing unavailable, inaccessible, withheld, unprocessed and not-yet-established information. Preserve contrary evidence and source-specific qualifications; do not claim global absence from an unsuccessful search or demand an exhaustive inventory of every product.**: partial. Missing: The supplied evidence does not establish whether all unknown or absent entries are unavailable, withheld, inaccessible, unprocessed, or simply not yet established.; The extent of missing or incomplete observations across crop and environmental series, and the country-specific impact of documented CDI qualifications, are not established by the supplied evidence.; The evidence does not establish whether the anticipated EFAS v6.0 fix was implemented by the reference date.

## Sources

1. 19.1.1.18. Fontosabb szántóföldi növények termésátlaga — https://www.ksh.hu/stadat_files/mez/hu/mez0018.html
2. 19.1.1.15. Fontosabb szántóföldi növények termésmennyisége — https://www.ksh.hu/stadat_files/mez/hu/mez0015.html
3. 19.1.1.12. Fontosabb szántóföldi növények betakarított területe — https://www.ksh.hu/stadat_files/mez/hu/mez0012.html
4. 19.1.2.4. A búza termelése vármegye és régió szerint — https://www.ksh.hu/stadat_files/mez/hu/mez0071.html
5. Combined Drought Indicator (CDI) — https://drought.emergency.copernicus.eu/data/factsheets/factsheet_combinedDroughtIndicator_v4.pdf
6. EDO European Drought Observatory — https://joint-research-centre.ec.europa.eu/european-and-global-drought-observatories/current-drought-situation-europe_en
7. Index of /climate/observations_hungary — https://odp.met.hu/climate/observations_hungary/

## Searches

- none

## Work left

- Passages not yet extracted: 0
- Evidence links not yet verified: 0
