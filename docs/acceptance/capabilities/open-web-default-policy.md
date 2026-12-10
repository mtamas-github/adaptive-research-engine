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

## Not covered

- `robots.txt` is not consulted, by the default or by specific rules.
- Paywall and sign-in detection is a fixed phrase list; a wall worded differently is not detected, and the page's visible public text would be retained as passages.
- Private personal information cannot be detected in page text; it is excluded only through the criteria, the path exclusions and the absence of logged-in access.
