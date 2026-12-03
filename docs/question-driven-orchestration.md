# Question-driven evidence research

Enable the reviewed orchestration on an evidence-first project with:

```yaml
acquisition:
  enabled: true
  processing_version: 2
  question_driven:
    enabled: true
```

`question_driven` is an optional generic policy. Frozen historical runs keep their old configuration fingerprints until an explicit compatibility revision. No document types, research topics, jurisdictions, source domains, methodology or business decisions are defined by this orchestration.

## Execution sequence

1. Restore saved acquisition, extraction, verification and answer receipts without provider calls.
2. Assess the original research requirements and completion criteria. Select bounded relevant verified support and provisional navigation; disclose the unselected corpus. No critic, whole-document processing or verification sweep is required first.
3. Consolidate provisional gap observations and select targeted queries for unresolved questions. Duplicate observations and duplicate scoped queries do not create additional tasks or repeated searches.
4. Acquire targeted sources through the existing search, URL-security and permission controls.
5. Extract selected whole passages and independently verify selected evidence groups. Preserve everything unselected, unavailable or permission-held; its existence does not force processing before coverage or reporting.
6. Reassess provisional answers. Continue only when answers gain verified support, improve their coverage state or resolve identified gaps, and useful scoped work remains within the existing limits. Increased claim counts or wording changes do not count as progress.
7. Save a usable answer report for every original requirement, with supporting evidence IDs, unresolved questions, human-only issues, a precise stop reason and the complete persisted findings appendix.
8. Optionally challenge material answer-bearing conclusions. Criticism is bounded, occurs after a durable report and performs no recursive source-inspection sweep. Retain any resulting deficiencies and human-review requirements. Resource exhaustion in an optional stage cannot erase the report or completed answers.

Question-assessment prose is provisional and uses registry-bound citations. It does not approve business decisions. Independent evidence validation, original-source restrictions, jurisdiction applicability and the project's independence requirements remain in force. Report rendering is deterministic and needs no paid writer call; model-generated question assessments supply the provisional answers, and application code supplies their citations and status.

## Stage resources

The default reviewed small-continuation policy is:

| Stage | Maximum model attempts | Maximum search attempts | Aggregate USD ceiling |
| --- | ---: | ---: | ---: |
| Coverage | 8 | 0 | 0.200 |
| Acquisition | 0 | 4 | 0.064 |
| Extraction | 6 | 0 | 0.080 |
| Verification | 8 | 0 | 0.200 |
| Report | 1 | 0 | 0.400 |
| Optional criticism | 2 | 0 | 0.030 |

These are ceilings, not spending targets or permission to exceed the investigation allocation. They total $0.974 and fit the existing investigation's $1.037446 remainder. The report reserve remains available even if a paid layout is unnecessary. Unspent amounts remain unspent; no financial budget is increased or reset. The current Opus profile cannot fit the optional criticism ceiling and therefore receives no new dispatch.

Override `question_driven.stages.<stage>.max_model_calls`, `max_search_calls` and `max_cost_usd` per project. `protected_stages: [coverage, report]` protects the remaining completion capacity. Stage accounting is durable under `baseline_id: question-driven-v1`; continuing the same run does not reset it. Global project/run/task financial guards, cumulative model counts, acquisition rounds and active processing time remain additional limits.

The provider-dispatch boundary enforces aggregate limits, so SDK transport retries, semantic repairs and nested inspections all consume the same stage allowance. Cached operations consume no additional calls. Provider-reported actual cost is used when available, otherwise usage-priced estimates; missing receipts retain conservative unresolved exposure. A local resource rejection before dispatch is recorded as undispatched and cannot create fictitious provider usage. Infrastructure errors and provenance violations remain explicit technical failures; already persisted answers still support a partial report.

## Recovery

`revise_question_orchestration()` in `services/processing_revision.py` applies an audited, narrow compatibility revision for unfinished processing. It retains previous settings, frozen acquisition inputs and source policy, execution history and all financial records. Reviewed critic gap maps may be attached as provisional leads with their source hashes; critic suggestions cannot waive an evidence policy.

Pending query and processing frontiers are checkpointed. Successful searches, source retrievals and accepted extraction/verification operations are reused. Original guard failures remain preserved. A partially processed document does not become globally complete merely because a bounded stage stopped. Prior answers are merged per requirement across progress checkpoints, so an interrupted reassessment cannot replace completed answers with empty placeholders.

The existing continuation command remains:

```sh
uv run research-engine run recover-acquisition RUN_ID TASK_ID --apply --allow-paid
```

Omit the last two flags for an unpaid preview. The command executes paid work only after that explicit authorisation.

## Offline acceptance

The actual-state replay uses an isolated copy of the existing project's records, content-hash checked artifacts, mocked provider/search/document transports, invalid provider credentials and kernel-enforced outbound network denial. Newly generated test claims are explicitly labelled simulation fixtures and never enter production. The same production orchestration is exercised for an unrelated laboratory equipment question without domain-specific code changes.

See [the current investigation's validation](recovery/question-orchestration-7b3a56db/offline-validation.md) and its clearly labelled simulation report. These demonstrate control flow and recovery, not new factual findings or future live research quality.
