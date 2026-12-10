# Required capability: following links found in retained documents

**Status:** required for factual research. Not implemented, and deferred beyond the current validation cycle by decision of 10 December 2026.

## Need

The engine finds documents only through search results and the brief's `known_urls`. The HTML reader keeps text and structure but discards `href`s. Original sources that a retained official document names and links to are therefore reachable only if a search happens to return them.

## Evidence from M3

**KSH maize production by county and region (19.1.2.5, `mez0072`):**
- It was never a search hit in any of the 24 searches.
- Its title appears in 13 retained KSH passages, each a "related tables" link.
- Wheat by county (19.1.2.4) was established; maize by county was not.

**HungaroMet observation directory (`odp.met.hu/climate/observations_hungary/`):**
- The directory was retained, but its subdirectories (`daily/`, `meta/`, `monthly/` and others) are links.
- No variables, periods or station coverage could be established.

## Requirements for a future design

- Generic: no publisher-specific rules or table identifiers. The acceptance checklist never enters engine inputs.
- Link candidates come only from retained documents, and are recorded with:
  - the linking document version;
  - the anchor text;
  - the passage locator.
- Candidates go through the same reviewed source policy as search hits: host, paths, restrictions and permitted formats. Unsupported formats (archives, binary spreadsheets) are recorded as access leads, not fetched.
- Candidates are prioritised against unresolved criteria. They share the existing fetch and dispatch ceilings with search, with no separate budget.
- Every followed link is traceable from the citing passage to the retrieved version.
