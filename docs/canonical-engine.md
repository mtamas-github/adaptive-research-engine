# Canonical research engine

This is the preparation snapshot preceding the first live benchmark. Current run state, the targeted NOAA permission correction and valid commands are documented in [the incident report](canonical-noaa-permission-fix.md).

The production package has one flat research controller: `services/acquisition.py:EvidenceAcquisition.run`. Both a fresh task and an ordinary same-protocol checkpoint resume enter that method. There is no alternate worker selector, V1/V2 controller, mixin chain, synthetic execution mode or incident-recovery backend. Historical configuration fields remain data-only for reading old snapshots and accounting.

## Measured footprint

These are physical Python lines, including comments/blanks. Immutable archives, migrations, fixtures and generated research artifacts are excluded from active production counts. They have not been deleted to reduce the numbers.

| Active footprint | Before | After |
|---|---:|---:|
| Production Python lines | 26,113 | 17,387 |
| Production Python files, including empty initializers | 83 | 59 |
| Nonempty production modules | 77 | 54 |
| Service lines | 16,758 | 11,082 |
| Nonempty service modules | 44 | 30 |
| Active test lines | 11,327 | 4,406 |
| Active test files | 30 | 16 |
| Locked packages, including dev/platform alternatives | 222 | 79 |
| Runtime dependency graph, excluding this package | 208 | 67 |

Production lines fell **33.4%**. Twenty-nine former Python files left the installed package; five consolidated files replace shared worker types, evidence contracts/processors and answer contracts/processors. The exact file inventory is in `canonical-footprint.json`. Old tests are preserved in the archive rather than counted as active regressions against removed implementations.

## Consolidated production path

1. Assess persisted knowledge against original questions and completion criteria, including current source permissions.
2. Prioritize material unanswered requirements, acquire permitted configured originals and targeted search results. Repeated physical searches reuse their immutable request/receipt while retaining separate requirement/intent uses.
3. Extract selected passages with persistent IDs, deterministic exact-text binding and idempotent provisional persistence; independently verify selected evidence links in batches.
4. Reassess question answers and coverage. Keep deferred evidence and queued questions explicit; continue while work is useful and the aggregate resource guards permit it.
5. Persist the concise question report, source citations, support status, limitations and unresolved requirements. Then perform only bounded optional factual criticism. An optional stage limit does not prevent reporting prior evidence.

There is one extraction implementation and one verification implementation in `services/evidence.py`, and one question assessment/report implementation in `services/answers.py`. Reporting binds references from persisted evidence; no paid writer or exhaustive claim appendix is required. Detailed claims, passages, source registries, operations and diagnostics are exported separately. Generic project/domain/milestone documentation remains configurable through the existing documentation service and templates.

`Engine.operation` owns physical dispatch checks, transport retries, at most two semantic correction attempts, rejected artifacts, exception classification and receipt recovery. Provider adapters each issue one physical attempt. Financial preflight and task/Director/synthesis settlement use durable operation receipts; a local failure is not proof of provider expenditure. Missing dispatched usage remains bounded or explicitly unresolved. Completed operations are reused; an uncertain dispatch without a validated result remains blocked. No automatic model fallback or premium escalation occurs.

## Removed from the default package

- Superseded acquisition V1/V2/question-wrapper branches, extraction/reporting mixins and quote-generation schemas/adapters.
- GPT Researcher workers, writer subprocesses, startup instrumentation and the alternate synthetic worker.
- Incident-specific acquisition/processing recovery, compatibility revision, financial preparation and continuation utilities.
- Replay, scale-validation and old smoke execution drivers and CLI routes.
- The mandatory GPT Researcher dependency and its unused dependency tree. LangGraph/PostgreSQL, provider clients, safe retrieval, provenance, source permissions, project/Director planning, human approvals, accounting and documentation remain.

The validated original source/test snapshot was in `legacy/pre_canonical` (now available only at git tag `pre-replacement`), outside the wheel, default test discovery and static checks. No production module imports that archive. The generic validated plan-repair capability now resides with transactional plan application in `services/strategy.py`.

## Corrected defects

- Budget/deadline exceptions retain their exact types and actionable resource-limit diagnostics; adapters do not convert them into provider failures. Every physical retry is independently guarded. Existing paid receipts survive a later resource guard.
- Planning sees access, processing and retention policy, rather than preferentially selecting metadata-only sources as usable evidence. Unknown discoveries receive no implicit permission.
- Only unique external documents with permitted available original passages consume usable-source capacity. Empty/rejected/restricted responses remain explicit outcomes and still consume the separate fetch allowance.
- Native workflow checks also corrected the research-only initial-plan gate loop, stale quote-oriented extraction prompt, physical-search cache/purpose identity mismatch, configured-original acquisition and caller-context mutation during repair. These are corrections in the existing path, not new controllers.

## Validation and preserved history

Final core-only regression run: **136 passed, 1 paid test skipped**. Tests used dummy API keys and macOS kernel outbound denial with only the isolated PostgreSQL test port allowed. The real Engine/LangGraph controller, retained passages, extraction, verification, question report, documentation, settlement, human checkpoint and new-process resume ran with clearly fictional provider/retrieval responses. Both search and known-original variants preserved completed receipts and performed no repeat calls on resume. No simulated finding was written to an agricultural project.

Ruff lint/format and mypy pass. A fresh core-only installation and wheel build succeeded without GPT Researcher or archived modules. `source-preflight.json` in the benchmark records separate unpaid real HTTP source checks; it is not research evidence.

The pre-change backup is `backup/20261203T061319Z-pre-canonical`. Its PostgreSQL dump was restored in a network-isolated temporary container. Subsequent comparison matched all 39 original database tables/row sets and 3,187 original research files byte for byte, excluding only the explicitly added benchmark project. See `canonical-preservation-validation.json`. No original ledger, expenditure, source permission, finding, decision, approval, snapshot or execution counter changed.

The agricultural run `7b3a56db-59d6-42cf-b35d-a9bf68ebdd11` remains readable/exportable and is rejected for execution by the canonical protocol guard. Actual historical diagnostics and a full export succeeded without old runtime imports; see `canonical-readiness-validation.json`. Historical executable continuation is intentionally unsupported.

## Next live milestone

Prepared project: `50472ee7-e667-4df3-bdf0-58ebab732347`.

Question: **How do tides and tidal currents differ, and how are they related?** The project contains two research criteria and no expected answers. Two NOAA-authored pages passed real safe retrieval and parsing. The reviewed policy permits their original prose/passages, excludes media and redistribution, credits NOAA, and explicitly counts the two pages as one institutional source group.

Proposed ceilings are $0.50 for project/run/investigation, 15 active investigation minutes, 20 enclosing active minutes, one task, one wave and 24 cumulative model calls. No run, budget record or paid dispatch has been created. The next milestone remains an actual live factual result, not an inference from offline fixtures. The benchmark README contains the full configuration, criteria and policy references.

After explicit approval of the paid benchmark:

```sh
uv run research-engine run start 50472ee7-e667-4df3-bdf0-58ebab732347 --profile benchmark --allow-paid
```

Afterward:

```sh
uv run research-engine run export-research RUN_ID --output projects/canonical-ocean-tides/results
```
