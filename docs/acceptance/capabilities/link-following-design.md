# Permission-aware link-following: implementation design

**Status:** for review. Not implemented. 10 December 2026.
**Requirement:** `link-following.md`.

## Scope and principles

- **Domain-independent.** No publisher, site or table rules. The acceptance checklist never enters engine inputs.
- **Same permission path as search hits.** Every link fetch is admitted by the existing URL safety check, the frozen source policy, the redirect-chain check and restriction markers. A link never widens permissions.
- **Existing stages only.** Link candidates are recorded at retention, offered to the existing assessor, and fetched through the existing `retain`. There is no new agent, model stage or orchestration layer.
- **Inside existing limits.** Link fetches share `max_fetches`, `documents_per_round`, `max_active_seconds` and `max_usd` with search. The only new setting is a traversal depth bound.
- **History preserved.** The change is additive (one new table and new provenance fields). No existing record is rewritten.

## 1. Retaining links at acquisition

**When links are read.** Links are read in `parse_html` during retention, from the bytes being read. This matters because passage-only sources keep no raw bytes, so links cannot be recovered later.

**HTML documents.**
- The existing structure walker also records each `<a href>`:
  - the raw `href`;
  - the anchor text, at most 300 characters;
  - its character span in the document text;
  - whether it sits in navigation or an aside;
  - the nearest preceding heading, and the table title if it lies inside a table, taken from the existing structure spans.
- `<base href>` is read once.
- Per document, at most 500 links are kept, in document order.

**Directory listings.** Server-generated indexes are ordinary HTML, so the same reader applies.
- Parent links (`../`, or an `href` that resolves to an ancestor) and column-sort links (query-only `?C=…`) are dropped by a generic rule: drop a link that resolves to the same path as the listing, or to an ancestor of it.

**Plain text.** URLs are found with a conservative pattern; there is no anchor text, and the context is the surrounding line.

**PDF.** Deferred. Link annotations (`/URI`) could be read later.

**Context and source permissions.**
- Context (about 400 characters around the anchor) is stored only when the anchor's span lies inside a passage that was retained.
- For a link in a withheld region or in navigation, only the URL and the anchor text are kept, so a passage-only source never yields more of its text than its permission allows.
- Each link records the passage that contains it, if any.

**Storage.** A new table, `document_links`, insert-only:

| Field | Meaning |
|---|---|
| `id`, `project_id`, `source_id` | Identity |
| `acquisition_document_id` | The exact linking version |
| `passage_id` | Nullable |
| `href` | As written |
| `url` | Canonical; null when unresolvable or unsafe |
| `anchor_text`, `context`, `heading` | As described above |
| `start`, `end` | Offsets in the version's text |
| `navigation` | Whether the link sits in navigation |
| `depth` | The linking document's depth + 1 |
| `status` | `candidate`, `duplicate`, `denied`, `lead`, `offered`, `fetched` or `failed` |
| `reason` | Why the status was set |
| `run_id` | The run that recorded it |

Unique key: (`acquisition_document_id`, `url`, `start`).

Each acquisition document also records `discovered_via` and `depth`:
- `{kind: search, query}` or `{kind: known_url}` at depth 0;
- `{kind: link, link_id, referrer_version}` at the referrer's depth + 1.

## 2. Resolution and canonicalisation

1. **Base URL:** `<base href>` if present and safe; otherwise the final URL of the redirect chain (not the requested URL).
2. **Schemes:** skip `mailto:`, `tel:`, `javascript:` and `data:`. Fragment-only links (`#x`) are dropped as self-references.
3. **Resolve** with `urljoin(base, href)`, then strip whitespace.
4. **Canonicalise** with the existing `canonical_url`. It already lowercases the host, removes fragments and credentials, rejects non-public and local hosts and non-standard ports, sorts query parameters and drops `utm_*`, `fbclid` and `gclid`. Using the same function as search keeps deduplication consistent with `retained_urls`.
5. **Self-links:** a link whose canonical URL equals the linking version's URL is dropped.

## 3. Permissions and safe retrieval

- At recording time each canonical URL is checked with `decide(policy, url)`:
  - **Not permitted:** status `denied`, with the policy reason, and also recorded through `record_denial`, as for search. It appears in the report's access leads, not as evidence.
  - **Permitted:** status `candidate`.
- At fetch time, the existing `retain` path applies unchanged: hop-by-hop redirect check, the fetch adapter's 5 MB cap, restriction markers, full-document or passage-only retention and the passage-length limit.
- **Formats.** A link whose path extension marks a format the engine cannot read (`.zip`, `.gz`, `.xlsx`, `.xls`, `.ods`, `.nc`, `.tif`, `.shp`, `.parquet` and similar) gets status `lead`: an access lead with its anchor text and context, never fetched. HTML, PDF, plain text, CSV and extension-less paths are fetchable.

## 4. Deduplication

| Situation | Handling |
|---|---|
| URL already retained in the project (any version), or already denied | `duplicate` |
| Several documents link to the same URL | One `candidate` per URL is offered; every referrer row is kept, and the referrer count is used in ordering |
| URL selected through a link and also returned by search in the same round | One `seen` set across known URLs, links and search hits; first claimant wins, and provenance records which path fetched it |
| Retained URL | Never re-fetched through a link (new versions come only from an explicit retention step, as today) |

## 5. Prioritisation against unresolved criteria

Two parts, both inside existing stages.

**a. Deterministic pre-filter (code, no model).** From `candidate` links, the code keeps those:
- not in navigation;
- within the depth bound;
- not `lead`, `denied` or `duplicate`.

It orders them by, in turn:
1. whether the linking version supplied verified evidence for a criterion still `unanswered` or `partial`;
2. depth, shallowest first;
3. referrer count;
4. position in the document.

The top 40 are offered, with anchor text, heading and context capped at about 300 characters each (12,000 characters at most).

This avoids keyword matching, which fails across languages (an anchor in Hungarian or German against English criteria).

**b. Selection by the existing assessor.**
- The assessment request gains an `unread_links` list (`L1…L40`), with each link's anchor text, heading, context, host and the criteria its linking document supports.
- The assessor's schema gains `follow_links: [{ref, criterion_ids, reason}]`, at most 6, validated against the offered refs, in the same way `next_queries` is validated.
- The prompt rule: select a link only when its anchor text or context indicates an original product, table, specification, price list or documentation page that would address a stated gap. A link is an access lead, not evidence.
- Selected links get status `offered` and carry the criteria into provenance. This mirrors `next_queries`: the assessor already decides what to search next, and it now also decides what to open next, in the same dispatch.

**Round 1.** No assessment has run yet, so no links are followed. Known URLs and search run as today.

## 6. Bounds and limits

| Bound | Rule |
|---|---|
| Depth | New `max_link_depth`, default 2 (search or known URL = 0; a link from it = 1; a link from that = 2). A listing of listings cannot crawl past it. |
| Per round | Link fetches and search fetches share `documents_per_round`. When both exist, links take at most half the slots (rounded up), then search fills the rest; either path takes all slots when the other has none. |
| Per run | `max_fetches`, `max_active_seconds` and `max_usd` are unchanged and shared. Every link fetch is admitted by the ledger like any fetch. |
| Model cost | Linked documents are extracted and verified under the existing ledger. Selection adds characters to the existing assessor request, not dispatches. |
| Storage | At most 500 links per document; anchor text and context are truncated as above. |
| Retained-only mode | No link fetching (it is acquisition). Links already recorded remain visible to assessment as access leads. |

## 7. Integration in the round

Current round: process → known URLs → search → process → assess.

New round:
1. `_process`.
2. Known URLs.
3. `links = followed(stage, previous)`: links selected in the previous assessment, re-checked against `seen` and the policy, within slots.
4. `retain(stage, links)`.
5. Search on the remaining slots.
6. `_process`.
7. `assess`: the request includes `unread_links` and returns `follow_links`.

**Code changes:**
- `Candidate` gains `via: Query | LinkRef` in place of `query: Query`.
- `corpus.retain` stores the links and `discovered_via`/`depth`.
- `knowledge` supplies the pre-filtered links to `assess`.
- The report's "Searches" section gains a "Links followed" list, and "Work left" counts links still offered but not followed.
- No other reporting change.
- **Stop rule:** a round that followed links has done work. When nothing is left to search or follow, the round stops as today (`no_useful_action`).

## 8. Generic examples

| Case | Linking document | Link | Expected handling |
|---|---|---|---|
| Statistical dataset | A national table page listing "related tables" with relative links | `../tables/t0072.html` "Production by region" | Resolved against the final URL; permitted path; offered when the regional criterion is open; selected; fetched at depth 1 |
| Statistical data directory | A server index of an open-data repository | `daily/`, `monthly/`, `meta/` | Parent and sort links dropped; `meta/` offered for the metadata gap; its listing at depth 2 links to files: `.csv` fetchable, `.zip` recorded as `lead`; nothing beyond depth 2 |
| Competitor website | A product overview page with header, footer and menus | `/features`, `/customers`, `/careers` in navigation; "See detailed specifications" in body | Navigation links stored without context and filtered out; the body link offered for the capabilities gap |
| Pricing page | A plans page linking to "Full price list (PDF)", "Terms of service" and a checkout on a payment host | `/pricing/price-list.pdf`; `https://pay.example-psp.com/...` | The PDF is offered for the price gap; the payment host is not reviewed, so `denied` and recorded; terms are offered only if a contract or licensing gap is open |
| Linked documentation | An API docs index with `<base href="/docs/v3/">` and fragment links | `rate-limits.html`, `#authentication`, `../v2/rate-limits.html` | Resolved against `<base>`; the fragment dropped; the v2 page stays a separate candidate whose version is shown in its anchor and heading so the assessor can avoid it |

## 9. Offline tests (before any live run)

**Fixtures:** synthetic HTML pages for the five examples above, plus:
- an `<a>` inside a withheld region and inside navigation;
- mixed relative and absolute links;
- a page whose redirect target differs from the requested URL;
- duplicated links across two documents;
- a link to a retained URL and a link to a denied host.

**Tests:**
- Resolution, canonicalisation and self-link removal.
- Context is stored only from retained passages.
- Policy denial is recorded through `record_denial`.
- Unreadable formats are recorded as `lead`.
- Deduplication across referrers and against retained, denied and same-round search URLs.
- Depth bound.
- Slot sharing with search.
- Assessor `follow_links` validation: unknown ref, over the limit, valid.
- Retained-only mode follows nothing.
- Existing records unchanged.

Scripted model stand-ins prove the plumbing only, not live selection quality.

**Live validation (separate approval).** The copied M3 versions have no raw bytes, so their links cannot be extracted retroactively. A live check needs the linking pages retained again under the new code, either:
- by `scripts/reretain_known.py`, which retrieves again ($0, disclosed); or
- in a fresh project.

Either way it is followed by one capped run.

## Not in this design

- Link annotations in PDFs.
- JavaScript-rendered links.
- Sitemap or `robots.txt` discovery.
- Following links on hosts outside the reviewed policy.
- Any change to source permissions.
