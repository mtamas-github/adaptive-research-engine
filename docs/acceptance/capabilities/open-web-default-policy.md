# Open-web default source policy

**Status:** implemented offline, 10 December 2026. Not yet used in a live run.

## Behaviour

- **Opt-in only.** A brief must set `sources.open_web_default: true`, and its permissions must contain exactly one reviewed `*` permission. Without the flag a `*` permission is ignored, as before, and policy digests, brief fingerprints and link states of existing projects are unchanged.
- **Decision order** (the same for search results, known URLs, links and every redirect hop): unsafe URL; denied host; any specific rule naming the host (its paths and exclusions decide, and the default never widens it); then the default.
- **Withheld hosts are denied.** With the default on, a host named by a pending, no-access or no-retention permission is denied rather than left to the default.
- **Retention.** The default keeps passages only (at most 8,000 characters each; the reviewed rule may set less), never whole documents. The `*` permission is refused if it allows whole documents, redistribution, path grants, or assigns evidential authority.
- **Restricted content.** Whatever the reviewed rule adds, the default refuses account, login, sign-up, checkout, cart, admin, inbox and similar path segments, and holds back pages whose text shows a paywall or sign-in wall. HTTP 401 and 403 responses fail permanently and are never retried or bypassed.
- **No authority.** Documents admitted by the default carry `rule: "*"` in their provenance. Nothing classifies them as primary, authoritative or independent.
- **Denials are policy-scoped** (see `defects/search-link-denial-handling.md`).

## robots.txt (added 10 December 2026)

- Every fetch, under the default or a specific rule, checks each hop's robots.txt (RFC 9309) before requesting it, inside `SafeFetch`, after the policy check. Requests identify themselves as `AdaptiveResearchEngine/1.0`; the group naming that token applies, else `*`; longest match wins, `Allow` wins ties, `*` and `$` are supported.
- robots.txt is fetched through the same safe retriever (public-address and redirect checks, 512,000-byte limit) and cached per origin for the run.
- Missing (4xx): everything allowed. Refusing the path, unsafe or too large: the hop is blocked, never requested, and recorded as a denial with the reason. Unreachable (429, 5xx, network): not cached; the fetch fails as retryable and is tried again later.
- Accounting: the number of robots.txt requests is recorded on the fetch's execution record (`robots_requests`), and their time counts in the fetch's active time. They are not counted against `max_fetches`.

## Retention limit as it stands

`max_passage_chars` is an aggregate allowance per document version, not a per-passage size (`corpus._passages`). Passages are kept in reading order until the allowance is used; the rest are recorded as withheld (hash and location only, no text). Splitting a page into passages cannot exceed it. Its limits:
- the allowance applies to each document version, so a changed page fetched again gets a new allowance (mostly overlapping text);
- it applies per URL, so a document spread over several URLs (pagination, print or section views) gets one allowance per URL;
- the kept text is the beginning of the page in reading order, not a selection of the evidence-bearing parts;
- raw bytes are not stored for passages-only rules.

No change has been made to this behaviour.

## Not covered
- Paywall and sign-in detection is a fixed phrase list; a wall worded differently is not detected, and the page's visible public text would be retained as passages.
- Private personal information cannot be detected in page text; it is excluded only through the criteria, the path exclusions and the absence of logged-in access.
