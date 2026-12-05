# Defect: Hungarian accented characters lost in KSH STADAT titles and text

**Found:** M3 attempt 5 (run `81f50a7a`, project `89ce902f`), 4–5 December 2026 | **Status:** recorded, not fixed | **Severity:** affects evidence quality, not integrity

## Symptoms

There are two separate faults.

1. **Source titles lose their accented letters.** For example, `19.1.1.18. Fontosabb szntfldi nvnyek termstlaga` should read `szántóföldi növények termésátlaga`. The title stored in `sources.title` is already stripped, and the report reproduces it.
   - Affected: mez0012, mez0015, mez0018, mez0071 and mez0073.
   - Not affected: KSH pages served as UTF-8 (`i_omn007a`, `ksh.hu/s/kiadvanyok/…`) and `ipa0035`, whose title survived.
   - The title comes from the search result (`pipeline/discovery.py`, `Candidate(decision.url, hit.title, …)`). The stripping appears to happen before the text reaches the engine.
2. **Page text has replacement characters.** For example, `B�za`, `hekt�r`, `Utols� friss�t�s`.
   - `services/retrieval.py` `_extract_text` decodes all non-PDF content as UTF-8 with `errors="replace"`. It ignores any declared charset.
   - The pattern is consistent with ISO-8859-2 or windows-1250 pages. This cannot be confirmed offline, because `ksh.hu` is passage-only, so no raw bytes are stored.

| Document | Replacement characters | Passages |
|---|---|---|
| ksh.hu `mez0073` | 969 | 25 |
| ksh.hu `ipa0035` | 883 | 9 |
| ksh.hu `mez0071` | 858 | 11 |
| ksh.hu `mez0015` | 604 | 6 |
| ksh.hu `mez0012` | 600 | 4 |
| ksh.hu `mez0018` | 594 | 5 |
| odp.met.hu `/climate/observations_hungary/` | 32 | 1 |

## Effect

- The report's source list shows damaged titles.
- Units and headings arrive damaged in the passages (`[kg/hekt�r]`, `B�za`). The models still read most of them; numbers and years are intact.
- Passage hashes are taken over the damaged text. A corrected decoding would produce new passages, under a new document version.

## Correction (offline; not undertaken)

- Decode HTML by the HTTP `Content-Type` charset or the `<meta charset>` declaration, falling back to UTF-8.
- Prefer the document's own `<title>` to the search result's title when it is available.
- Add a regression test using an ISO-8859-2 fixture page.
