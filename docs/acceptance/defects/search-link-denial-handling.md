# Outstanding defect: search and link denials are handled differently

**Status:** open. Recorded 10 December 2026. Not corrected; no correction is authorised yet.

## Inconsistency

| | Link-following (`pipeline/follow.py`) | Search and known URLs (`pipeline/discovery.py`) |
|---|---|---|
| Where a denial is kept | `link_states`, keyed by project, frozen policy hash and URL | `audit_events` (`source_denied`), keyed by project and URL only |
| Effect of a denial | Applies only under the policy that made it; a later policy decides afresh | Every later run of the project skips the URL (`corpus.denials`), whatever policy it uses |
| Decision at use | Re-decided under the current policy before every offer and fetch | Not re-decided once recorded |

So a URL refused under one reviewed policy stays suppressed for search and known URLs even after the policy is widened, while the same URL reached as a link would be offered again. A restriction-marker denial (content-based) is likewise permanent for search but policy-scoped for links.

## Consequence

This is not a permission breach: nothing refused under the current policy is fetched by either path. The risk is over-suppression: after a policy review, search-discovered and known URLs can stay unreachable. Link denials are also recorded as `source_denied` audit events (for the report), so a link refused under an old policy also suppresses that URL for search.

## Correction (not implemented)

Make search and known-URL deduplication policy-aware in the same way as links: keep the policy hash with each denial, and re-decide recorded denials under the current policy. Content-based denials (restriction markers) should apply only to the version and policy that found them.
