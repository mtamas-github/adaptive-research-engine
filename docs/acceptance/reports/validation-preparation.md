# Isolated validation of the research-quality corrections: preparation

**Date:** 10 December 2026.
**Code:** `368a057`, plus the two pre-validation fixes below.

**Status:** prepared, not executed. No paid call has been made. M3 project `89ce902f` is byte-identical to its fingerprint taken before preparation (sources, documents, passages, claims, evidence, usage, runs, dispatches, audit events). The production database is unchanged.

## Pre-validation checks

### 1. Evidence sets beyond the six-passage limit

**Finding:** confirmed defect, now fixed.
- A claim citing more than six passages of one version was split into consecutive sets.
- A set too large for the verifier context was verified link by link.
- In both cases a link was rejected as `partial` when the part it was shown did not establish the claim, a factual rejection made without seeing the complete evidence.

**Fix:**
- When a claim's set cannot be judged whole, a link that does not establish the claim alone is now marked `unverifiable`, with the reason recorded.
- A link that contradicts the claim is still rejected, because that does not depend on the rest of the set.

**Tests:** `test_claims_beyond_the_set_limit_are_partial_views` and `test_an_evidence_set_beyond_the_limit_is_not_rejected_as_unsupported`.

### 2. Contradictory sources versus superseded writer conclusions

**Finding:** confirmed gap, now fixed.
- Consolidation protected any statement the writer labelled `contradictory`. A writer's own framing on one source could therefore never be replaced.

**Fix:** protection now requires a source conflict: the statement is contradictory and cites opposing evidence or evidence from more than one document version. A conclusion drawn from incomplete or wrongly scoped evidence (for example "no dataset was identified" in a partial view) can be dropped only when kept statements replace it. Anything else the consolidation leaves out is reinstated.

**Test:** `test_only_conflicting_sources_are_protected_from_being_superseded`.

**Limit:** whether an absence conclusion is wrongly scoped is judged by the writer, under the prompt rules. Code enforces only the replacement and protection rules; it cannot recognise such wording generically.

### 3. Copying versus retrieving again

The validation project was prepared by copying, with no retrieval: `scripts/copy_retained_versions.py`.

**Copied exactly:** each named version's source, version descriptor and passages:
- text, offsets and locators;
- content, raw, text and policy hashes;
- retrieval time and retention decisions;
- decoding, structure and the titles as read.

**Not copied:** run tags and extraction marks, which belong to M3. Each copy records `copied_from`: project, record id and originating run.

**Checked after copying:**
- 76 of 76 passages and 8 of 8 descriptors match their originals.
- 0 passages fail their hash check.
- The project has no claims, evidence, runs, usage, dispatches or audit events.

**Earlier re-retrieval, disclosed:** `scripts/reretain_known.py`, used in validation step 2, does retrieve the URLs again. It was not used here. In step 2, all re-fetched bytes were identical to attempt 5's (same raw hashes); only the reading changed.

## Validation project

| Item | Value |
|---|---|
| Database | `research_live_test` (disposable) |
| Project | `84227b9d-600d-4b16-9b50-038e76a2f035`, "Validation — research-quality corrections (copied M3 sources)" |
| Brief | `config/acceptance/m3-validation.yaml` |

**Brief contents:**
- The M3 question, six criteria, reviewed permissions file and model profiles, unchanged.
- `mode: retained_only`, `max_usd: 0.5`, `max_active_seconds: 1800`.
- Default ceilings: 4 rounds, 60 model dispatches (8 reserved for the report), 25% of USD reserved for the report.
- The acceptance checklist is not in the brief, prompts, configuration or project.

### Source inventory (copied versions)

| Source | M3 version | Reading | Passages (withheld) | Characters |
|---|---|---|---|---|
| KSH 19.1.1.12 harvested area (`mez0012`) | `5f21af3b` | html-structure-v2, ISO-8859-2 | 5 | 9,961 |
| KSH 19.1.1.15 production (`mez0015`) | `72c1ac67` | html-structure-v2, ISO-8859-2 | 6 | 13,427 |
| KSH 19.1.1.18 yield (`mez0018`) | `b88a2449` | html-structure-v2, ISO-8859-2 | 6 | 11,747 |
| KSH 19.1.2.4 wheat by county (`mez0071`) | `de52c492` | html-structure-v2, ISO-8859-2 | 14 | 30,885 |
| KSH 4.1.21 (1990–) (`i_omn007a`) | `24d0a660` | html-structure-v3, UTF-8 | 3 | 6,886 |
| Copernicus CDI factsheet v4 (PDF) | `92c4f344` | attempt 5 (PDF text) | 11 | 24,004 |
| JRC EDO current drought situation | `0e3a0d71` | attempt 5 | 30 (5) | 60,000 |
| HungaroMet `odp.met.hu` observation directory | `a4ddf84b` | attempt 5 (pre-correction decoding) | 1 | 759 |
| **Total** | | | **76 (5)** | **157,669** |

**Notes on the inventory:**
- **Version choice:** for each source, this is the current non-quarantined M3 version.
- **Titles:** the KSH source rows keep M3's damaged search titles, and their versions carry the decoded titles. This exercises title preference.
- **HungaroMet:** the directory version predates the encoding correction, so its text shows replacement characters. It is kept as found.
- **Stored bytes:** no version has retained original bytes; all are passage-only.

## Execution command (for approval)

```bash
ARE_DATABASE_URL=postgresql+asyncpg://research:research@127.0.0.1:55432/research_live_test ARE_CHECKPOINT_URL='postgresql://research:research@127.0.0.1:55432/research_live_test?options=-csearch_path%3Dcheckpoints' uv run --env-file .env research-engine pipeline run config/acceptance/m3-validation.yaml --allow-paid
```

## Estimates

| Stage | Dispatches | Basis | Expected cost (USD) |
|---|---|---|---|
| Extraction (`luna_low`) | 17 | Exact offline packing: 71 passages, 248,623 request characters | 0.02 (at most 0.045 if every reply reached 4,096 tokens) |
| Verification (`terra_medium`) | 12–17 | 150–260 links (these versions produced 190 in M3); about 1,000 input and 130 output tokens per link | 0.25–0.43 |
| Assessment (`luna_low`) | 1 | One filled request, about 56,000 characters | 0.005 |
| Report (`terra_medium`) | 2–4 | One call if the evidence fits; otherwise 2–3 parts plus 1 consolidation | 0.06–0.12 |
| **Total** | **32–39 of 60** | | **0.34–0.50** |

**Conservative maximum: $0.50.**
- The ledger admits each dispatch against its worst-case bound and refuses any that could exceed `max_usd`, so spend cannot pass $0.50.
- The M3 investigation total would then be at most $1.531704 of $2.

**Expected stop:** `no_useful_action` after round 2 (round 1 processes, assesses and finds nothing left).

## Coverage risks

1. **Research share.** Research may use 75% of the ceiling ($0.375). At the high end of the verification estimate, the ledger would stop verification with links still pending (`resource_limit`), and the report would be written from the reserve. That would be a budget outcome, not a failure of the corrections; any pending links would be reported.
2. **Consolidation may not run.** It runs only if the verified evidence exceeds one writer request (about 48,000 characters, roughly 130 distinct claims).
   - Otherwise the single-call path (direct answer and tables) is exercised, and consolidation stays covered by offline tests only.
   - The JRC page is included partly so that the evidence is large enough to split.
   - Dropping it would lower cost by about $0.12–0.15, but would probably prevent the consolidation path.
3. **Fakes are not proof.** Offline tests show the plumbing; only this run shows how the live models use evidence sets, the filled assessment and consolidation.

## What the run exercises

| Correction | Exercised by |
|---|---|
| Collective verification | KSH tables continuing across passages (5–14 passages per table); claims citing several passages become evidence sets |
| Assessment selection | One filled request against more than 12 relevant items for most criteria, with omitted counts |
| Report consolidation | Parts plus consolidation if the evidence splits; otherwise the direct answer and tables |
| Source titles | Damaged search titles on the source rows, decoded titles on the versions |

## Not covered

- **Link-following:** maize by county and HungaroMet variables need link-following, which is recorded as a required future capability (`docs/acceptance/capabilities/link-following.md`).
