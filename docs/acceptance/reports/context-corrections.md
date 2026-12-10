# Source context, structure and encoding corrections (offline)

**Date:** 5 December 2026 | **Branch:** `controller-replacement` | **Paid calls:** none | **External fetches:** none

These corrections address the causes found in the M3 attempt 5 continuation assessment (`m3-attempt5-continuation-assessment.md`) and the encoding defect (`../defects/ksh-character-encoding.md`). All tests are offline and use scripted model, search and fetch boundaries. **They show that the inputs are correct; they are not evidence of how a live model will judge.**

## What changed

**1. Document context.** Extraction and verification requests now carry a `documents` block, kept separate from the evidence. Each entry has:
- the canonical URL;
- the title and its basis (`document` or `search_result`);
- the publisher, where the document declares one;
- the document version (text hash and retrieval date);
- the text quality (the decoding used and the count of replacement characters).

The prompts say that metadata identifies the source and establishes nothing else, and that a `search_result` title never establishes a fact. Claims can cite only passages: a document label is rejected as a reference.

**2. Structure-aware passages.**
- **At retention**, HTML is read block by block, with one table row per line (cells separated by ` | `). The spans of headings, table captions, column-heading rows and in-table section rows are recorded on the document version (`structure`). Headings inside navigation, asides, headers and footers are not treated as structure.
- **At request time**, each passage lists its context: the heading outline, plus (inside a table) that table's caption, column headings and latest section row. Each context item is an exact quotation of its own span, with the locators of the passages it was quoted from. It is never joined to the passage text, and an item that would need withheld text is left out.
- **Claims and verdicts** name the context they rely on (`context_refs`). Each evidence link records its context (passage ids, offsets, SHA-256 of the quoted text). Each verdict records the context offered and relied on.
- **Rejections:** a claim citing context from another document, or unknown context, is rejected. A verdict citing context not offered with its link is not accepted.
- **Limits:** context is capped at 600 characters per item and 1,200 per passage, and is counted in batch packing.
- **Version boundaries:** context is taken only from the same document version. Within a table, only that table's headings are used.
- **Scope:** the implementation is generic. It contains no source-specific identifiers, answers or domain assumptions.

**3. Character encoding.**
- Decoding follows the byte-order mark, then the HTTP charset, then `<meta>`, with WHATWG label meanings (e.g. `iso-8859-1` is read as windows-1252).
- **Unknown labels** are recorded and ignored.
- **Conflicting declarations** are recorded and resolved: bytes that are valid UTF-8 are read as UTF-8 if either declaration says UTF-8; otherwise the first declaration that decodes without error wins.
- **A legacy declaration on valid multi-byte UTF-8** is treated as wrong and recorded.
- **Bytes undecodable under the chosen encoding** are replaced, counted and recorded as `degraded`.
- **With no declaration,** the bytes must be valid UTF-8, or the decoding is recorded as degraded.
- **Titles:** the document's own `<title>` is preferred over the search result's, unless it was damaged by decoding.
- **Where recorded:** the decoding record, the title read, the search title and the publisher are kept on the document version.

**Historical records.** The same bytes read the corrected way form a new document version: the text method is part of the version's policy hash. Earlier versions, their passages, hashes, evidence, verdicts and source rows are not modified. Documents retained before these corrections get metadata only, with no structural context.

Files:
- `services/html_document.py` (new): decoding and HTML structure.
- `services/document_text.py`: `read_document`.
- `services/retrieval.py`: the legacy path now honours BOM and `<meta>`.
- `pipeline/context.py` (new): metadata and context.
- `pipeline/retain.py`, `pipeline/corpus.py`: retention records; context on evidence links.
- `pipeline/extract.py`, `pipeline/verify.py`: requests and validation.
- `pipeline/knowledge.py`: report titles prefer the document's own.
- `pipeline/prompts/extractor.txt`, `pipeline/prompts/verifier.txt`, `pipeline/boundary.py`: prompts and wire contract.
- `agents/evidence.py`: `context_refs` on claims and verdicts.
- `scripts/context_preview.py` (new): a read-only before-and-after preview.

## Tests

`make check`: ruff, mypy (77 files) and **266 passed, 2 skipped**. Of these, 24 are new.

The two skipped tests:
- the live-provider test;
- the opt-in M3 test, run separately against `research_live_test` (read-only): **passed**.

| Requirement | Test |
|---|---|
| UTF-8, ISO-8859-2, Windows-1250 decoding (header and `<meta>`) | `test_html_document.py::test_declared_encodings_decode_exactly` (6 cases); `test_a_byte_order_mark_wins` |
| Missing, invalid, conflicting declarations; damage recorded | `test_missing_declaration_requires_utf8_and_records_damage`, `test_unknown_labels_are_recorded_and_ignored`, `test_conflicting_declarations_are_resolved_and_recorded`, `test_a_legacy_declaration_on_utf8_bytes_is_recorded_as_wrong`, `test_undecodable_bytes_under_a_declaration_are_counted_not_dropped`; `test_source_context.py::test_undeclared_legacy_bytes_are_recorded_as_degraded` |
| Accented titles, units, headings preserved | `test_structure_keeps_accented_titles_units_and_headings`; `test_retention_decodes_the_declared_encoding_and_records_what_it_read` |
| Context across table passage boundaries | `test_continuation_passages_get_their_own_table_context_only`; `test_extraction_and_verification_receive_document_and_table_context` |
| Multiple tables with different units | the same two tests: a passage inside the second table never receives the first table's headings, and its claim needing them is rejected |
| Extraction and verification both receive context | `test_extraction_and_verification_receive_document_and_table_context` |
| Explicit references for multi-passage claims | the same test: evidence and verdict records name the context passages, offsets and hashes |
| Rejection when context is genuinely absent | `test_without_structure_the_needed_context_is_absent_and_the_claim_fails`; `test_claims_and_verdicts_cannot_use_context_they_were_not_given`; `test_context_needing_withheld_text_is_never_sent` |
| Historical records and hashes preserved | `test_historical_versions_evidence_and_hashes_are_untouched`; `test_retained_m3_passages_get_metadata_but_no_invented_context` (opt-in, real attempt 5 rows) |
| Context and resource limits | `test_context_is_bounded`; `test_requests_with_context_stay_within_the_reply_limit` |

## Limitations

- **The retained M3 passages cannot gain structure.** They were cut from flattened, mis-decoded text, and `ksh.hu` is passage-only, so no raw bytes were kept. Their inputs gain metadata only: a `search_result` title, `decoding: not recorded`, and the count of replacement characters.
- **Unrecognised table titles.** Structure is recognised from HTML headings (`h1`–`h6`), `<caption>`, `<thead>`/all-`th` rows and spanning section rows. A title set in a styled `div` or `p` is not recognised. How the KSH pages mark up their titles is unknown offline.
- **PDFs are unchanged.** They get no structure.
- **More characters per request.** Context is deduplicated per request, but it still adds characters, so extraction may need somewhat more calls.

## Proposed validation against project `89ce902f` (each step needs approval)

1. **Done (offline, free).** The preview below confirms that the existing passages receive metadata and no invented context.
2. **Re-retrieve the retained KSH table pages (no model calls, $0).** Fetch the already-retained URLs once, under the unchanged reviewed permissions: mez0012, mez0015, mez0018, mez0071 and i_omn007a.
   - The fetches are stored as new document versions of the same sources. Nothing existing is altered.
   - Discovery skips retained URLs, so this needs a small retention-only script that calls `retain()` with those URLs.
   - Then check offline:
     - which charset KSH declares, and whether decoding is clean;
     - whether the table title and unit are recognised as structure;
     - the actual passage and context inputs, using `scripts/context_preview.py`.
   - **Stop here if** the decoding is degraded or the title and unit are not recognised.
3. **Retained-only continuation (paid, within the approved $0.50 and the existing limits).** It processes the new versions' passages and the existing backlog.
   - Estimated cost: about $0.35–0.45. Most of it is the 90 JRC links already judged immaterial, which this mode cannot skip.
   - Afterwards, write a consolidated report with a fresh coverage assessment and spend reconciliation. Compare it with attempt 5 on:
     - the units and periods of mez0012, mez0015 and mez0018;
     - the binding of the 1990–2025 rows to their tables;
     - accented titles;
     - verdicts that rely on recorded context, with no claim resting on a `search_result` title.

## Validation step 2: re-retrieval (10 December 2026)

Run `90541fcd` (`retention_only`) used `scripts/reretain_known.py` under the unchanged reviewed permissions.
- **Retrieval:** 5 fetches, 5 new document versions, 34 passages; nothing withheld, denied or failed.
- **Spend:** $0. No model call or search.
- **Bytes:** identical to attempt 5 (same raw hashes).

| Page | Declared | Decoding | Title (from the document) | Unit recognised as structure | Column headings |
|---|---|---|---|---|---|
| mez0012 | header and meta `iso-8859-2` | clean | 19.1.1.12. Fontosabb szántóföldi növények betakarított területe | `h1` … `[ezer hektár]` | yes |
| mez0015 | header and meta `iso-8859-2` | clean | 19.1.1.15. … termésmennyisége | `h1` … `[tonna]` | yes |
| mez0018 | header and meta `iso-8859-2` | clean | 19.1.1.18. … termésátlaga | `h1` … `[kg/hektár]` | yes |
| mez0071 | header and meta `iso-8859-2` | clean | 19.1.2.4. A búza termelése vármegye és régió szerint | block labels (`Betakarított terület, hektár`, `… termés, tonna`, `Termésátlag, kg/hektár`) | yes |
| i_omn007a | header `UTF-8`, meta `iso-8859-2` (conflict recorded) | clean, UTF-8 | 4.1.21. … (1990–) | block labels `ezer hektár`, `ezer tonna`, `kg/hektár` | in a separate `<table>`; not carried |

**The encoding defect is confirmed and corrected.** The pages declared ISO-8859-2 all along, and the earlier reading ignored the declaration.

**Findings:**
1. **A classification defect, corrected offline.** In mez0071, the first block label sits directly below the column headings and was classified as a column heading. Column headings are always carried, so passages in the production and yield blocks would have received the area label as well as their own.
   - Corrected in `html-structure-v2`: a row with a single label in a wider table is a section row once headings or data have begun, and a caption before them. Label rows are written as the label alone.
   - Regression test: `test_label_rows_below_headings_are_sections_and_above_them_captions`. `make check`: 267 passed, 2 skipped.
   - The five versions retrieved in step 2 keep the v1 structure. Stored records are not rewritten.
2. **Column headings in a separate table (i_omn007a).** The page puts its column headings in a separate `<table>` from the data. Under the rule that one table's headings are never used for another, its data passages receive the block labels and units but not the crop names. This is accepted as a limitation.
3. **A related-content heading in the outline.** A "Kapcsolódó adatvizualizációk" (related data visualisations) `h2` precedes each table outside any navigation element, so it appears in the heading outline that is passed as context. It is left as found: telling such headings apart would need site-specific rules.

**Unchanged:**
- **History:** every passage, document, source, claim and evidence record of attempt 5 has the same hashes as before.
- **Project usage:** 5 new usage rows at $0. Total spend is still $0.675971.
- **Production database:** unchanged.

### Step 2, second retrieval (10 December 2026)

- **Quarantine:** the five v1 versions from run `90541fcd` were marked `quarantined` (superseded before processing; none had evidence). This excludes them from extraction and evidence. Nothing else was changed.
- **Re-retrieval:** run `6fb4b8c7` (`retention_only`) re-fetched the five pages under `html-structure-v2`: 5 versions, 34 passages, $0, same bytes, clean decoding.
- **mez0012, mez0015, mez0018:** unchanged and correct. The `h1` carries the title and unit, and the column headings are recognised.
- **mez0071:** now correct. All three block labels are section rows, so a passage in the yield block receives only `Termésátlag, kg/hektár`, with the column headings and title.
- **i_omn007a:** still wrong. Its data table has no column headings of its own, so v2 classified the table's first block label ("Betakarított terület, ezer hektár") as a caption, which is always carried. A passage in the yield block therefore received both the area label and `Termésátlag, kg/hektár`.
  - Corrected offline in `html-structure-v3`: a top label row followed directly by data is a section row. It is a caption only when column headings follow it.
  - Regression test: `test_a_top_label_with_data_directly_below_is_a_section`. `make check`: 268 passed, 2 skipped.
  - v3 does not change the four mez versions: their label rows follow column headings, or they have none. Only the i_omn007a v2 version is affected.

**State:**
- 32 document versions, 5 of them quarantined.
- 49 passages waiting for extraction: 34 new, and the 15 attempt 5 backlog passages.
- Attempt 5 history hashes unchanged. Project spend still $0.675971. Production database unchanged.

### Step 2, i_omn007a under v3 (10 December 2026)

- **Quarantine:** the i_omn007a v2 version from run `6fb4b8c7` was quarantined (no evidence).
- **Re-retrieval:** run `c9abc671` (`retention_only`) re-fetched the page under `html-structure-v3`: 1 version, 3 passages, $0, clean UTF-8.
- **Result:** all three block labels are section rows. The area passage receives only `Betakarított terület, ezer hektár` and the yield passage only `Termésátlag, kg/hektár`, each with the table title. The column headings stay in their separate table and are not used.

**Ready for step 3:**

| Document | Version used |
|---|---|
| mez0012, mez0015, mez0018, mez0071 | v2, run `6fb4b8c7` (identical under v3) |
| i_omn007a | v3, run `c9abc671` |

- 6 versions quarantined.
- 49 passages waiting for extraction: 34 new, and the 15 attempt 5 backlog passages.
- Attempt 5 history hashes unchanged. Project spend $0.675971. Production database unchanged.

## Before and after: extractor passage inputs

Generated by `scripts/context_preview.py`. No model call. Passage texts are cut at 260 characters for this record.

## Retained passages (project, read-only)

**Before**

```json
{
  "passages": [
    {
      "ref": "P1",
      "text": "19.1.1.18. Fontosabb sz�nt�f�ldi n�v�nyek term�s�tlaga 19.1.1.18. Fontosabb sz�nt�f�ldi n�v�nyek term�s�tlaga [kg/hekt�r] Men� T�bl�k jegyz�ke .XLSX .CSV Inform�ci�k Utols� friss�t�s: 2026. szeptember 30. M�dszertan Oszt�lyoz�sok – F�ld- �s vet�ster�let Oszt�l … [2400 characters]"
    },
    {
      "ref": "P2",
      "text": "gye �s r�gi� szerint T�j�koztat�si adatb�zis kapcsol�d� adatk�rei Fontosabb gy�m�lcsf�l�k term�seredm�nyei Fontosabb sz�nt�f�ldi n�v�nyek �s z�lds�gf�l�k, valamint a gyep �s a n�d term�seredm�nyei, 2009-t�l H�gtr�gy�zott alapter�letre vonatkoz� adatok 2016-t�l … [2107 characters]"
    },
    {
      "ref": "P3",
      "text": "(Agr�rium 2023 �ssze�r�s adatai alapj�n) F�stmentes vil�gnap – 2024.�november�21. Magyar statisztikai �vk�nyv, 2023 – grafikonok A keny�r �nnepe, augusztus 20. Nemzetk�zi s�rnap, 2024 T�R-K�P, 2022 – A Duna–Tisza k�zi Homokh�ts�g Magyar statisztikai �vk�nyv, 2 … [2400 characters]"
    },
    {
      "ref": "P4",
      "text": " 44 540 18 390 1 170 2 150 27 470 10 600 13 590 5 450 3 140 2000 3 600 4 150 2 770 2 000 1 670 1 850 1 390 1 620 1 550 1 700 34 350 15 290 960 1 840 16 010 9 410 9 360 4 240 2 500 2001 4 310 6 220 3 530 2 370 2 450 2 110 2 020 1 960 1 870 1 620 43 780 21 280 1 … [2400 characters]"
    },
    {
      "ref": "P5",
      "text": "019 5 290 8 060 5 590 3 490 3 230 5 420 2 910 3 030 3 030 1 770 58 490 23 590 2 210 2 500 31 500 15 340 13 220 4 820 3 150 2020 5 470 8 580 5 680 3 200 2 990 4 760 2 830 2 770 2 830 1 580 60 440 23 380 2 420 2 260 33 720 11 810 12 500 4 500 3 460 2021 5 930 6  … [1048 characters]"
    }
  ]
}
```

**After**

```json
{
  "documents": [
    {
      "ref": "D1",
      "url": "https://www.ksh.hu/stadat_files/mez/hu/mez0018.html",
      "title": "19.1.1.18. Fontosabb szntfldi nvnyek termstlaga",
      "title_basis": "search_result",
      "publisher": null,
      "publisher_basis": null,
      "version": "11843491859b, retrieved 2026-12-04",
      "text_quality": {
        "decoding": "not recorded",
        "replacement_characters": 594
      }
    }
  ],
  "context": [],
  "passages": [
    {
      "ref": "P1",
      "document": "D1",
      "locator": "characters 0:2400",
      "context": [],
      "text": "19.1.1.18. Fontosabb sz�nt�f�ldi n�v�nyek term�s�tlaga 19.1.1.18. Fontosabb sz�nt�f�ldi n�v�nyek term�s�tlaga [kg/hekt�r] Men� T�bl�k jegyz�ke .XLSX .CSV Inform�ci�k Utols� friss�t�s: 2026. szeptember 30. M�dszertan Oszt�lyoz�sok – F�ld- �s vet�ster�let Oszt�l … [2400 characters]"
    },
    {
      "ref": "P2",
      "document": "D1",
      "locator": "characters 2400:4507",
      "context": [],
      "text": "gye �s r�gi� szerint T�j�koztat�si adatb�zis kapcsol�d� adatk�rei Fontosabb gy�m�lcsf�l�k term�seredm�nyei Fontosabb sz�nt�f�ldi n�v�nyek �s z�lds�gf�l�k, valamint a gyep �s a n�d term�seredm�nyei, 2009-t�l H�gtr�gy�zott alapter�letre vonatkoz� adatok 2016-t�l … [2107 characters]"
    },
    {
      "ref": "P3",
      "document": "D1",
      "locator": "characters 4507:6907",
      "context": [],
      "text": "(Agr�rium 2023 �ssze�r�s adatai alapj�n) F�stmentes vil�gnap – 2024.�november�21. Magyar statisztikai �vk�nyv, 2023 – grafikonok A keny�r �nnepe, augusztus 20. Nemzetk�zi s�rnap, 2024 T�R-K�P, 2022 – A Duna–Tisza k�zi Homokh�ts�g Magyar statisztikai �vk�nyv, 2 … [2400 characters]"
    },
    {
      "ref": "P4",
      "document": "D1",
      "locator": "characters 6907:9307",
      "context": [],
      "text": " 44 540 18 390 1 170 2 150 27 470 10 600 13 590 5 450 3 140 2000 3 600 4 150 2 770 2 000 1 670 1 850 1 390 1 620 1 550 1 700 34 350 15 290 960 1 840 16 010 9 410 9 360 4 240 2 500 2001 4 310 6 220 3 530 2 370 2 450 2 110 2 020 1 960 1 870 1 620 43 780 21 280 1 … [2400 characters]"
    },
    {
      "ref": "P5",
      "document": "D1",
      "locator": "characters 9307:10355",
      "context": [],
      "text": "019 5 290 8 060 5 590 3 490 3 230 5 420 2 910 3 030 3 030 1 770 58 490 23 590 2 210 2 500 31 500 15 340 13 220 4 820 3 150 2020 5 470 8 580 5 680 3 200 2 990 4 760 2 830 2 770 2 830 1 580 60 440 23 380 2 420 2 260 33 720 11 810 12 500 4 500 3 460 2021 5 930 6  … [1048 characters]"
    }
  ]
}
```

## Synthetic ISO-8859-2 table page

Old reading: 209 replacement characters, 3 passages. Corrected reading: iso8859-2 (http_header), 0 replacement characters, 3 passages. The second passage of each:

**Before**

```json
{
  "passages": [
    {
      "ref": "P1",
      "text": "82 1973 363 195 1974 374 208 1975 385 221 1976 396 234 1977 407 247 1978 418 260 1979 429 273 1980 440 286 1981 451 299 1982 462 312 1983 473 325 1984 484 338 1985 495 351 1986 506 364 1987 517 377 1988 528 390 1989 539 403 1990 550 416 1991 561 429 1992 572 4 … [2400 characters]"
    }
  ]
}
```

**After**

```json
{
  "documents": [
    {
      "ref": "D1",
      "url": "https://stats.example.gov/tables",
      "title": "Példa táblák",
      "title_basis": "document",
      "publisher": "Példa Hivatal",
      "publisher_basis": "document",
      "text_quality": {
        "decoding": "iso8859-2 (http_header)",
        "replacement_characters": 0
      }
    }
  ],
  "context": [
    {
      "ref": "C1",
      "document": "D1",
      "kind": "heading",
      "origin": "characters 0:2386",
      "text": "Első tábla: éves érték [kg/egység]",
      "level": 1
    },
    {
      "ref": "C2",
      "document": "D1",
      "kind": "table_header",
      "origin": "characters 0:2386",
      "text": "Év | Alma | Körte"
    }
  ],
  "passages": [
    {
      "ref": "P1",
      "document": "D1",
      "locator": "characters 2386:4785",
      "context": [
        "C1",
        "C2"
      ],
      "text": "1955 | 165 | 1118\n1956 | 176 | 1131\n1957 | 187 | 1144\n1958 | 198 | 0\n1959 | 209 | 13\n1960 | 220 | 26\n1961 | 231 | 39\n1962 | 242 | 52\n1963 | 253 | 65\n1964 | 264 | 78\n1965 | 275 | 91\n1966 | 286 | 104\n1967 | 297 | 117\n1968 | 308 | 130\n1969 | 319 | 143\n1970 | 330  … [2399 characters]"
    }
  ]
}
```
