# M3 attempt 5: offline assessment of a retained-only continuation

**Date:** 5 December 2026 | **Run:** `81f50a7a` | **Project:** `89ce902f` | **Database:** `research_live_test`

**Decision: no continuation was executed. No paid call was made.** The approved retained-only continuation (up to $0.50) was assessed offline first, as instructed. It cannot recover the missing KSH table metadata, and the backlog it would process does not address the material gaps. The attempt 5 report is unchanged. No consolidated report was generated, because no new evidence was produced.

## 1. The retained originals do contain the missing information

`ksh.hu` is a passage-only source. Its retained "original" is therefore the full extracted page text, stored as contiguous passages: 2,400 characters each, with no gaps or withheld text. For the four tables, every passage is retained with its text.

| Table | Unit in the text | Column or block headings | Periods in the text |
|---|---|---|---|
| mez0012 (19.1.1.12, harvested area) | `[ezer hektár]` | `Év Búza Kukorica …` | 1990 to 2025, plus a 2026 row |
| mez0015 (19.1.1.15, production) | `[tonna]` | `Év Búza Kukorica …` | 1990 to 2025, plus a 2026 row |
| mez0018 (19.1.1.18, yield) | `[kg/hektár]` | `Év Búza Kukorica Árpa …` | 1990 to 2025; 2026 preliminary, maize `..` |
| mez0071 (19.1.2.4, wheat by county) | Block heading `Betakarított terület, hektár` | `Területi egység 2000 … 2026`, plus name and level columns | 2000 to 2026 by county and region; a comparability break marked in 2020 |
| i_omn007a (4.1.21, discontinued) | Block headings `ezer hektár`, `ezer tonna`, `kg/hektár` | `Év Gabonafélék Búza … Kukorica …` | 1990 to 2020; last updated 8 February 2021 |

So the sources answer most of the open checklist items:
- the units;
- the separation of area, production and yield;
- national coverage to 2025;
- county coverage from 2000 for wheat.

## 2. The passages do not preserve enough table context

A KSH table page is cut into fixed 2,400-character passages, which separates the context from the data.

- **The table identity and unit** appear only in passage 1, the page header. For example, `19.1.1.18. … termésátlaga [kg/hektár]`.
- **The column headings** appear once, in the passage where the table begins. In mez0018 that is passage 3, after about 2,000 characters of navigation links.
- **The data rows after that** (2000–2018 and 2019–2026 in mez0018) carry no table name, unit, headings or publisher.

Extraction and verification see only the passage text, with no document title, URL or publisher (`pipeline/extract.py` `build`, `pipeline/verify.py` `build`). The stored verdicts show the consequence:

| Claim | Verdict and the verifier's reason |
|---|---|
| mez0018: "… termésátlaga, with the unit [kg/hektár]" | Rejected: "KSH is not identified in the excerpt" |
| mez0012: "… betakarított területe, with the unit [ezer hektár]" | Rejected: "KSH is not identified in the supplied passage" |
| mez0018: entries for 2000–2018 under wheat and maize | Rejected: "this passage contains no crop headings" |
| mez0018: entries for 2019–2026 | Rejected: "no crop headings identify the 2026 maize column" |
| mez0015: entries for 1997–2011 and 2012–2026 | Rejected: crop headings, measure and units absent |
| mez0018 and mez0015: entries from 1990 under the headings | Verified, but each says "does not identify the measure or units" |

The extractor itself saw neighbouring passages in the same batch and linked the data to the headings correctly. The verdicts then failed because verification checks one link against one passage.

In addition, the KSH STADAT body text is mis-decoded: `B�za`, `hekt�r` (see the separate defect record). Numbers, years and most headings survive, but every accented word is damaged.

## 3. Retained-only mode cannot recover this without application changes

- **The table passages are settled.** All passages of mez0012, mez0015, mez0018, mez0071 and i_omn007a are already marked extracted for all six criteria (`extracted_for` holds six keys). `Corpus.unextracted` would not select them again.
- **The rejected verdicts are final.** `Corpus.pending_links` selects only `unverified` links, so the rejected unit claims would not be re-examined.
- **Re-processing would fail in the same way.** Even if these passages were processed again, extraction and verification would see the same isolated passages, with no document identity or headings.
- **The mode has no targeting.** Retained-only processes the whole backlog, in creation order. It has no way to prioritise particular findings.

Recovering the information requires changes to the application, which were not made:
- give extraction and verification document context (title, URL, publisher);
- carry table headings and units across passage boundaries;
- decode by the declared charset.

## 4. The pending work is not material to the open items

| Backlog | Size | Content | Relevance to open items |
|---|---|---|---|
| JRC current drought situation page | 90 links (43 claims) | Fortnightly CDI bulletins, March–November 2026; reliability caveats | None. The Copernicus item is already met; these claims are drought conditions, not data properties |
| KSH Statistical Review 2020/06 (agricultural history) | 14 passages, 6 links | 1920s–1990 history; a 1922–1944 wheat and maize yield chart | None. It names no current dataset, identifier, unit or coverage, and its periods fall outside the proposed 2012+ overlap |
| i_omn007a (4.1.21) | 11 links (6 claims) | Units of the three measures; coverage to 2020; table title | Low. It is the only relevant backlog, but each claim spans passages (e.g. `ezer hektár` in passage 1, `ezer tonna` and `kg/hektár` in passage 2), the table identity is absent from passages 1–2, and the table was discontinued in 2021. The same per-passage rejections are likely |
| EDO map page | 1 passage | Navigation text | None |

**Expected outcome of executing:** about $0.25–0.35, mostly verifier calls on the 90 JRC links. It would produce a fresh report with at best one or two more verified statements about a discontinued table. The open items it cannot reach are:
- units and periods of mez0018, mez0015 and mez0012;
- binding the 1990–2025 rows to their tables;
- the mez0072 maize county table, which was never retained;
- the HungaroMet series, periods and stations.

## 5. Financial position

No spend since attempt 5. The project has spent $0.675971 of $2; all 101 dispatches are settled and reconciled. The approved $0.50 is unused.

## 6. What would close the gaps (for decision; not undertaken)

These are application changes. Each needs approval, and all can be checked offline against the retained passages of this project, at no cost.

1. **Document context.** Send the document title, URL and publisher with each passage to extraction and verification.
2. **Table headings across passages.** Carry a table's heading line (title, unit, column headings) into its continuation passages.
3. **Charset decoding.** Decode HTML by its declared charset (defect record, below).

A later live check would then need a fresh retention of the KSH pages. The existing passages were built under the old decoding and, being settled, would not be re-processed.
