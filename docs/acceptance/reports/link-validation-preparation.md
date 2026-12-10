# Link-following validation: preparation

**Date:** 10 December 2026.
**Code:** `ebbf1c4` (link-following and extractor checks).
**Status:** prepared, not executed. No model call has been made.

## Preparation steps

1. **Migration.** `f3c2a9d14b07` was applied to the disposable `research_live_test` only. The production `research` database is still at `e01a48b7c531`, and its counts are unchanged. M3 project `89ce902f` matches its fingerprint, and validation project `84227b9d` is unchanged (99 claims, 126 links, 26 usage rows, $0.281979).
2. **Project.** `b29a829a-3641-4142-8d43-6e442814350b`, "Validation — link-following (re-fetched M3 starting pages)".
3. **Re-fetch.** `scripts/reretain_known.py` gained a `--retained-in PROJECT` option, which accepts URLs another project already holds. The bytes are fetched again, never copied.
   - **Run:** `8397f15c`, retention-only: 2 fetches at $0, nothing denied or failed.
   - **KSH 19.1.1.12 page (`mez0012.html`):** bytes identical to the M3 copy (same raw hash); 5 passages, none withheld.
   - **HungaroMet observation directory:** bytes differ from M3's copy (the listing's dates changed); 1 passage.
   - **Reading:** both were read as `html-structure-v4` with no decoding damage.
4. **Brief.** `config/acceptance/m3-links.yaml`.

## Links

| Count | KSH page | HungaroMet directory | Total |
|---|---|---|---|
| Anchors found | 117 | 25 | 142 |
| Not followable (self, parent directory, unusable `href`) | 1 | 3 | 4 |
| Excluded by retention permissions (outside retained passages) | 0 | 0 | 0 |
| Recorded | 116 | 22 | 138 |
| Duplicate rows (same URL twice) | 0 | 9 | 9 |
| Distinct URLs | 116 | 13 | 129 |
| Excluded by destination permission | 1 | 0 | 1 |
| Unsupported format | 1 (the same link) | 0 | 1 |

**Notes:**
- **Duplicates:** the directory gives each subdirectory an icon link and a name link.
- **Destination permission:** the one refused link is `mez0012.xlsx`, excluded by the reviewed `ksh.hu` rule. It is also an unreadable format.
- **Navigation flag:** no link carries it, because neither page marks navigation with `nav`, `header`, `footer` or `role=navigation`.

## Assessor offer (computed offline, read-only)

There are 40 offers (the cap), totalling 21,772 characters in the request. 88 further permitted, readable links were not offered this round.

| Target | Offered | Position |
|---|---|---|
| KSH 19.1.2.5 "A kukorica termelése vármegye és régió szerint" (maize by county and region, `mez0072.html`), heading "Kapcsolódó STADAT-táblák" | Yes | L32 |
| HungaroMet `10_minutes/`, `10_minutes_wind/`, `avg_daily/`, `daily/`, `daily_rain/`, `gas_daily/`, `hourly/`, `meta/`, `monthly/` | Yes, all nine | L9, L12, L15, L18, L21, L24, L27, L30, L33 |

Other relevant offers:
- the KSH national tables (19.1.1.15 production at L16, 19.1.1.18 yield at L20);
- 19.1.2.4 wheat by county (L31);
- the KSH agricultural methodology page (L6);
- the table's CSV download (L4).

No destination URL was supplied manually. Every target came from links in the two re-fetched pages.

### Offer-quality defects found, then corrected before the paid run

1. **Empty anchor text.** The nine HungaroMet subdirectories are offered with empty anchor text. Each URL's first occurrence is the empty icon link, and the named link is dropped as a duplicate. The URL itself (for example `.../observations_hungary/daily/`) is still shown, so the assessor can identify them by address.
2. **Sort links.** The directory's four column-sort links (`?C=N;O=D` and similar, anchor texts "Name", "Last modified", "Size", "Description") take L1, L3, L5 and L7. They are offer slots spent on links that lead back to the same listing.

Neither defect hid a target, but both reduced offer quality.

**Corrections** (`pipeline/follow.py`, approved; 2 new tests; full suite 300 passed, 4 skipped):
- When several records name one URL, the offer shows the record with non-empty anchor text first, then the longer context. All records are kept.
- A link back to the listing's own path whose query only sets the server-index sort column and order (`C`, `O`) is not offered. Other query URLs, including pagination, are.

**Offer after correction** (recomputed offline):
- **HungaroMet subdirectories:** all nine, at L1, L4, L7, L10, L13, L16, L19, L22 and L25, each with its name as text (for example "daily/", "meta/").
- **Maize-by-county table (19.1.2.5):** L29.
- **Sort controls:** none offered.

**Packing into a complete assessor request** (60,000-character limit; evidence filled first, then discovery, then links, measured on the whole request; heavier cases use the 87 verified items of validation project `84227b9d`):

| Verified evidence in the request | Links carried | Maize table | HungaroMet subdirectories |
|---|---|---|---|
| 0 (this project's first round, before extraction) | 40 of 40 | L29 | 9 |
| 15, 30, 45 or 60 items (all included) | 40 of 40 | L29 | 9 |
| 75 items (all included) | 37 of 40 | L29 | 9 |
| 87 items (all included) | 28 of 40 | not carried | 9 |

Links not carried in a round are not counted as offered, so they move ahead of offered-but-unchosen links in the next round. The first assessment in this run will see only the starting pages' evidence (6 passages).

## Depth

The starting pages are depth 0; every offered link is depth 1.
- **Depth 1 (fetched):** a fetched subdirectory listing such as `daily/` or `meta/` records its entries at depth 2, which `max_link_depth` 2 still allows to be offered and fetched.
- **Depth 2 (fetched):** a listing reached at depth 2 is read, and its file names appear in its passages, but its own links (depth 3) are not offered.
- **Unreadable files:** archive files at any depth are recorded but never offered.

So one further level of directory traversal fits within the default limit, and no more.

## Reducing ordinary search with existing settings

- **`queries_per_round: 1`:** at most one new search per round, so at most 4 searches.
- **`documents_per_round: 2`:**
  - **Rounds 2–4:** a search is always pending, so selected links start with 1 slot per round, search fetches at most 1 document, and any slot search leaves unused goes back to links.
  - **Round 1:** the assessor has not yet selected links, so search can take both slots.
- **`max_searches` stays at 24.** Lowering it is not usable: reaching the search ceiling stops the whole run (`CountLimit`), which would end it before links are followed.
- **Search can't be switched off.** Full mode always sends the question in each required language once (`required_language_queries`). Retained-only mode follows no links by design.

**Trade-off:** at least 3 link fetches are guaranteed (rounds 2–4), more when search finds nothing new. Links selected in round 4 cannot be fetched within 4 rounds.

## Effective configuration

| Setting | Value |
|---|---|
| Mode | `full` |
| Known URLs | The two starting pages (already retained, so not fetched again) |
| Policy | The M3 reviewed permissions file (7 rules), unchanged |
| Models | planner, extractor and assessor `luna_low` (`gpt-6-luna`); verifier and writer `terra_medium` (`gpt-6.1-terra`) |
| `max_usd` | 0.5 (research share 0.375) |
| `max_active_seconds` | 1800 |
| Rounds | 4 |
| Model dispatches | 60 (8 for the report) |
| Searches / fetches | 24 / 48 |
| Per round | 1 query, 2 documents |
| `max_link_depth` | 2 |

## Command (for approval)

```bash
ARE_DATABASE_URL=postgresql+asyncpg://research:research@127.0.0.1:55432/research_live_test ARE_CHECKPOINT_URL='postgresql://research:research@127.0.0.1:55432/research_live_test?options=-csearch_path%3Dcheckpoints' uv run --env-file .env research-engine pipeline run config/acceptance/m3-links.yaml --allow-paid
```

## Cost estimate

| Item | Bound or expectation (USD) |
|---|---|
| Planner, 1 call | about 0.002 |
| Starting pages: 6 passages, about 10–15 links verified | 0.02–0.03 |
| Searches: at most 4, at most 2 credits each | at most 0.064 (expected about 0.03) |
| Search documents: at most 5 | 0.05–0.20 (a large page such as the JRC drought page alone verified about 90 links for about $0.14) |
| Followed links: 3–6 (a county table about 14 passages and 25 links; listings 1 passage) | 0.05–0.10 |
| Assessor: 4 calls of up to 60,000 characters | about 0.012 |
| Writer: 1–3 calls | 0.04–0.10 |
| **Expected total** | **0.20–0.45** |

**Conservative maximum: $0.50.** The ledger refuses any dispatch whose worst case would pass it.

**Budget:**
- **M3 total:** at most $1.813683 of $2 ($1.313683 spent so far).
- **Research share:** if research reaches its $0.375, the run stops with `resource_limit` and the report is written from the reserve.
