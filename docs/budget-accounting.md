# Budget accounting, reconciliation and agricultural recovery

## Pipeline runs and reconciliation limits

This section is current. The rest of this document records the accounting of the retired strategic controller as it was.

- **Charging.** The pipeline ledger admits each call against the brief's limits and records one usage row per call. A model call's cost is computed from the token counts the provider reports and the model profile's configured prices (`cost_kind = reported`), not read from the provider's invoice; a call without token counts is estimated at its bound. A call that never settled (crash, supersession, cancellation) is charged at its admission bound, marked interrupted, and keeps that charge even if a late receipt arrives.
- **`budget summary`** reports historical and pipeline rows together, including interrupted charges.
- **`budget reconcile-generation` and `budget reconcile-search`** match provider generation IDs or search request IDs stored in a usage row's receipts. Pipeline usage rows store no such IDs, so these commands apply only to historical rows of the retired controller.
- **`budget adjust`** requires the historical project, run and task budget rows; pipeline runs create none, so pipeline usage rows cannot be revised by an adjustment.
- **Adjustments are not seen by the ledger.** A recorded accounting adjustment changes the reported views, not the usage rows the pipeline ledger sums when it enforces a brief's limits.
- **No provider-side check.** Nothing compares the pipeline's computed costs with the provider's billing; `budget provider-usage` only fetches billing metadata for manual comparison.

Current receipt-settlement correction: see [PDF persistence recovery](recovery/pdf-persistence-7b3a56db/README.md).
Complete provider usage is settled independently of downstream task success.
Structured-model and Tavily transports record durable dispatch/receipt events;
only dispatched operations without complete usage require unreconciled exposure
and applicable contingency. Known Tavily credits remain a standard-rate USD
estimate without an automatic uncertainty charge. Local document persistence
failures do not create provider expenditure. Missing historical usage remains
conservative. The historical recovery snapshots below retain their original values.

The engine separates **expenditure** from **scheduling exposure**. The agricultural ledger, budgets, initial approved plan, task history, reviews, objectives, methodology, evidence requirements and deliverables were not modified. No research/search/inference was executed. Read-only provider billing metadata was fetched; no provider settings were changed. The new migration was tested only in a separate disposable database.

## Accounting formulas

Each settled operation records five amounts in `UsageRecord.details.accounting`:

- `confirmed`: provider-reported USD cost, only for the identified operation.
- `token_estimated`: costs calculated from returned token counts where actual cost is unavailable.
- `search_estimated`: observed or explicitly forecast search credits converted at a configured conservative USD/credit rate.
- `unreconciled`: retained exposure for dispatched work whose cost cannot yet be reconciled; this is not a confirmed charge.
- `contingency`: an explicit bounded uncertainty allowance, distinct from both estimates and active reservations.

`exposure = confirmed + token_estimated + search_estimated + unreconciled + contingency`

`available scheduling budget = approved limit − settled exposure − active reservations`

Project, run and lifetime task checks all use this formula under ordered PostgreSQL row locks. `ResearchBudget.spent` remains the existing materialized **settled-exposure** counter for schema compatibility; it is not an invoice total. `UsageRecord.cost` is the original immutable ledger entry. The financial summary uses its components and any later append-only revisions. USD exposure rounds upward to six decimal places per settled entry.

On completion, an unused reservation is released. Missing Tavily billing does **not** convert a $10 reservation into $10 of expenditure. With complete model receipts but missing search usage, the default policy adds a forecast of basic searches at $0.008/credit plus $0.50 contingency. Both are labelled estimates/exposure. If a call was interrupted without a complete receipt, the unmeasured remainder of its reservation remains held: 75% unreconciled and 25% contingency. Already measured components remain separate. If measured usage already exceeds the reservation, an additional minimum $0.50 contingency remains; overspending is recorded and blocks further dispatch, not suppressed to fit a cap. Proved undispatched preflight failures incur no invented charge. A failed structured-output validation with complete usage is costed from its receipts, rather than charged its entire reservation.

Default configuration is in `config/accounting.yaml` and can be overlaid per execution profile. No contingency expires automatically. The 48-hour reporting-delay setting is an operational recheck horizon, **not** an automatic release timer or a guarantee about provider reporting latency.

### Token estimates and duplicate protection

`estimated model cost = ((input − cached input) × input rate + cached input × cached rate + output × output rate) / 1,000,000`

Output totals include reasoning tokens; reasoning is recorded separately but never added twice. Cache-read tokens are part of total input, never extra input. `cached_input_per_million` is optional on model profiles. If no verified cache price is configured, cached input conservatively uses standard input pricing and `cache_discount_known=false`. Current existing profiles retain this conservative default. Provider actual cost supersedes the corresponding estimate; the two are never added for the same invocation.

Receipts retain request/generation identifiers, cached input counts, reasoning counts, and optional configured `provider_project_id` / `provider_api_key_id`. These configured identifiers are attribution hints, not evidence that an aggregate belongs to a task. Local callback IDs are kept separate from provider generation IDs. Identified repeated receipts are deduplicated, preferring a later actual cost; distinct calls with identical token counts remain distinct. Parent task settlement owns child-worker receipts once. Charged operation revisions prevent cached operation results from becoming fresh charges on a later workflow attempt.

### Adaptive reservations and enforcement

For completed model-usage samples in the same project:

`forecast model cost = max(observed model cost × 2 × scope/quality scaling factor)`

The scaling factor is at least one and includes worker duration, resolved project depth/breadth, standard/deep search volume, model prices, output limits, agent changes and verification passes. Missing samples use a $1.50 model forecast. Add forecast search cost and contingency, apply the $2 minimum, round upward to $0.25, and cap at the existing lifetime task ceiling. The sample value excludes old blanket allocation charges and search contingency. For hybrid standard depth 2/breadth 3 with two iterations, the conservative forecast is 20 basic searches ($0.16); actual recorded requests replace that forecast when available.

This is a scheduling allocation, not permission to spend beyond a task ceiling. Workers receive 65% of the reservation for retrieval/model work, split into 80% model and 20% search sub-allowances. Callbacks reserve the next model call's conservative input/output/retry envelope, including concurrent in-flight calls and unresolved failures, before dispatch. Search checks likewise precede dispatch. Remaining agent calls use conservative per-call preflight estimates, measured consumption and search exposure against the reservation. Exhaustion preserves partial artifacts and fails explicitly; it does not silently truncate evidence or weaken methodology. The original task ceiling remains $10. Truly active operations with unknown outcomes retain their reservation until explicitly resolved.

These checks constrain this engine's scheduling and dispatch. They are not an instantaneous provider billing guarantee: requests already accepted, billing lag, other applications sharing a key and provider pricing changes can cause overages. OpenAI supports explicitly enforced organization/project spending limits; a monitoring limit or alert alone does not stop requests, and enforcement can lag. Check the provider's actual enforcement setting. OpenRouter offers per-key limits; Tavily uses plan/credit controls. No provider limit was changed here. See [OpenAI spending controls](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform) and [OpenRouter key controls](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key).

## Provider capabilities and permission checks

| Provider | Available integration | Attribution and limitations |
| --- | --- | --- |
| OpenAI | Paginated `GET /v1/organization/usage/completions` and `/organization/costs`; UTC windows, project/key filters, token grouping and monetary line items | Requires separate `OPENAI_ADMIN_KEY`, not an ordinary inference key. Cost buckets can filter/group API-key IDs and project IDs; they do not establish which engine task made each request. No automatic task allocation from overlapping aggregate windows. |
| OpenRouter | `GET /api/v1/generation?id=...` and `/api/v1/key`; actual generation cost and key totals | Uses the ordinary Router key for its accessible generations/key. Listing/managing other keys requires a management key, which is not requested or used. Exact unique stored generation matching can replace one estimated component automatically after explicit `--apply`. Key totals remain an independent comparison. |
| Tavily | Search responses request `include_usage=true`; record request ID, parameters, successful/failed request count and credits. `POST /logs` can reconcile exact IDs. `GET /usage` supplies a key aggregate when logs are restricted. | Logs require an active paid plan/PAYGO. Credits are consumption, not USD invoices. An exact credit receipt can refine an estimate; USD remains estimated and contingency remains. Missing response IDs on interrupted requests prevent automatic matching. No plan upgrade is performed. |

Authenticated read-only checks returned **OpenRouter key usage $0.4274** and **Tavily key usage 13 credits**. Tavily logs returned HTTP **403**, so the client fell back to the explicitly unattributed key aggregate. `OPENAI_ADMIN_KEY` is **absent**. These results are preserved in `docs/recovery/accounting-951a9baa/provider-*.json`. They do not alter the ledger. The dashboard's illustrative OpenAI $1.58 and Router $0.43 are not confirmed agricultural task costs; earlier tests may overlap their periods.

To enable OpenAI reconciliation, have an authorized organization administrator provision an administrative credential with access to usage/cost reads and put it in `OPENAI_ADMIN_KEY`. The client never substitutes `OPENAI_API_KEY`. Supply the actual provider project/key IDs as filters; engine UUIDs are not provider project IDs. Scope access as narrowly as the provider permits and keep the admin credential out of worker environments. It is not needed for research inference. Ordinary OpenAI project service-account keys and project membership do not imply organization billing access.

Provider results can arrive late or be unavailable after interrupted requests. Empty windows, 404s, 403s, truncated log windows and incomplete pagination do not mean zero spend and do not release exposure. Retry metadata reads after the configured delay or obtain a provider export. Aggregate allocation and revised already-final provider charges require explicit human review. Automatic generation reconciliation requires exactly one persisted receipt owner. Accounting import files cannot claim provider verification; only the dedicated authenticated reconciliation path supplies it.

Primary references: [OpenAI completion usage](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/completions), [OpenAI costs](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs), [OpenRouter generation metadata](https://openrouter.ai/docs/api/api-reference/generations/get-generation), [Tavily search response](https://docs.tavily.com/api-reference/endpoint/search), [Tavily logs/access restrictions](https://docs.tavily.com/documentation/api-reference/endpoint/logs), [Tavily standard credit pricing](https://docs.tavily.com/documentation/api-credits).

## Historical reconciliation preview

The prepared adjustment releases **only** the unsupported remainder of the completed regulatory allocation. It retains all known model costs, a forecast search estimate and contingency. It does not refund the unreceipted market or earlier failed-planning attempts.

| Project measure (USD) | Current ledger | Conditional approved preview |
| --- | ---: | ---: |
| Approved budget | 25.000000 | 25.000000 |
| Regulatory settled exposure | 10.000000 | 1.200875 |
| Market unreceipted exposure | 10.000000 | 10.000000 |
| Earlier failed-planning exposure | 2.000000 | 2.000000 |
| Initial and wave Director estimates | 0.283250 | 0.283250 |
| Total settled exposure | 22.283250 | 13.484125 |
| Active reservations | 0 | 0 |
| Available scheduling budget | 2.716750 | 11.515875 |

The regulatory components are **$0.209936 confirmed**, **$0.3309388 token-estimated**, **$0.160 search-estimated** and **$0.50 contingency**. Across the project the confirmed subtotal remains $0.209936 and token estimates $0.6141888; the other $12 remains unreconciled exposure. The preview is a scheduling scenario, not a complete provider invoice. It does not allocate the remaining Router key usage ($0.217464) to the project.

Comprehensive retains the existing high-quality assignments, hybrid **standard** research, depth **2**, breadth **3**, maximum **20 tasks**, **3 waves**, concurrency **2**, worker timeout **1,800 seconds**, and active allowance **7,200 seconds**. It preserves already-consumed active time and excludes approval waiting. Initial plan approval remains preserved. The validated recovery plan still retries the two original questions with new execution identities and defers the five unsupported contradiction followups; it has not been applied.

The observed $0.5408748 model sample is scaled by **2 × 3** (the longest changed scope/quality factor is the worker duration increase), plus $0.16 search and $0.50 contingency: $3.9052488, rounded upward to a **$4 reservation per retry**. Two retries plus the next $2 Director reservation require **$10 of scheduling capacity**. The conditional project capacity is $11.515875, leaving **$1.515875**. The conditional run capacity is $13.515875. **The existing $25 is sufficient under this forecast; no $50 increase is recommended.** Actual research costs remain unknown until receipts return. If the configured allocation proves insufficient, execution stops with preserved partial work and requires review; quality is not silently lowered.

## Recovery commands

Read-only preparation and inspection, already authorized and performed:

```sh
.venv/bin/research-engine budget summary d17312c7-b359-4d68-84b3-2a324bde786d --details
.venv/bin/research-engine budget prepare-recovery d17312c7-b359-4d68-84b3-2a324bde786d 951a9baa-942f-4058-9587-ba3b14e98848 --profile comprehensive --output docs/recovery/accounting-951a9baa
.venv/bin/research-engine budget adjust --file docs/recovery/accounting-951a9baa/adjustment-1.yaml
```

**The following ledger/configuration/review changes require explicit authorization and were not executed.** After approval, first deploy the additive migration (original rows remain intact), apply the reviewed adjustment, then configure the paused run and submit the retained scheduling repair:

```sh
.venv/bin/research-engine db migrate
.venv/bin/research-engine budget adjust --file docs/recovery/accounting-951a9baa/adjustment-1.yaml --apply --approve-adjustment
.venv/bin/research-engine budget summary d17312c7-b359-4d68-84b3-2a324bde786d
.venv/bin/research-engine run configure-recovery 951a9baa-942f-4058-9587-ba3b14e98848 --profile comprehensive --note 'Approved technical recovery; retain the $25 limit, project requirements and historical costs'
.venv/bin/research-engine plan repair f1ebdf63-0749-4e76-9fdc-5aa95292d942 --file docs/recovery/951a9baa-wave-repair.yaml --note 'Technical retry/defer recovery; preserve approved initial plan and all business requirements'
```

The last command returns new `plan_id` and `review_id` values. Inspect the proposal, then approve **only the scheduling repair**, not business recommendations. The old invalid plan remains rejected:

```sh
.venv/bin/research-engine plan show d17312c7-b359-4d68-84b3-2a324bde786d NEW_PLAN_ID
.venv/bin/research-engine review resolve NEW_REVIEW_ID approved --note 'Approve technical retries and deferrals only; business recommendations remain unapproved'
.venv/bin/research-engine task list d17312c7-b359-4d68-84b3-2a324bde786d
```

Find the new task whose `provenance.retry_of` is `55f4b051-d162-46dc-86c9-e0d1e4eac6c4`. Resolve the unsupported-decision review by requesting that existing retry, not approving proposed actions:

```sh
.venv/bin/research-engine review resolve de4f389b-b109-4598-a225-ed9a580a617b investigate --investigation-task-id NEW_REGULATORY_RETRY_TASK_ID --note 'No business recommendation approved; obtain original evidence first'
.venv/bin/research-engine review list d17312c7-b359-4d68-84b3-2a324bde786d
```

Only after explicit paid-execution approval and resolution of pending reviews:

```sh
.venv/bin/research-engine run resume 951a9baa-942f-4058-9587-ba3b14e98848
```

**Do not run `budget set-limit ... 50`.** The former incident report's $50 example predates these accounting corrections. No new project/run or replacement business specification is required. Applying the adjustment does not resume anything, approve reviews or change the budget limit. All original usage rows and historical failed records remain available.

## Financial CLI and delayed reconciliation

- `budget summary PROJECT [--run-id RUN] [--details]`: compact expenses/exposure, provider/run/task/agent breakdown; details add ledger rows and component revisions.
- `budget adjust --file FILE`: preview only. `--apply --approve-adjustment` appends a reviewed revision with reason/evidence key, checks the expected revision and updates project/run/task exposure by the signed difference. It never changes historical usage rows or approved limits. Duplicate evidence is idempotent. Do not reconcile while a driver is active.
- `budget provider-usage openai --start UTC_EPOCH --end UTC_EPOCH --provider-project-id PROVIDER_PROJECT --api-key-id PROVIDER_KEY --output FILE`: metadata only; requires `OPENAI_ADMIN_KEY`. Router/Tavily use their ordinary keys for accessible key-scoped metadata. No raw provider error bodies or credentials are printed.
- `budget reconcile-generation GENERATION_ID`: authenticated Router metadata and exact persisted receipt matching; preview by default, `--apply` records a final generation revision. No duplicate or aggregate allocation.
- `budget reconcile-search REQUEST_ID --start UTC_EPOCH --end UTC_EPOCH`: exact Tavily log matching; preview by default. `--apply` refines estimated search dollars from confirmed credits, retaining USD uncertainty. Log access restrictions leave the hold unchanged.
- `budget reconcile RUN`: retains historical diagnostic output and now also includes effective project/run financial summaries.

The API clients and automatic exact-match reconciliation paths are covered with mocked provider responses. Live metadata verification covered Router key totals and Tavily restricted-log fallback only. OpenAI billing reads and historical per-request automatic reconciliation remain unavailable without the missing permissions/identifiers. No background billing polling or automatic aggregate-to-task allocation is enabled. An operator can rerun the explicit metadata commands after the reporting delay.

## Validation

**184 tests passed; 1 paid test skipped.** After the final provider/agent attribution change, all **16 accounting regressions** passed again. Ruff lint and formatting, strict mypy (53 source files), offline dependency-lock checks, the additive migration consistency check and unpaid Comprehensive configuration checks passed. The only warning is an upstream LangChain community-loader deprecation. Tests run against `research_accounting_tests`, separate from the real `research` database. Coverage includes completion below allocation, missing search cost, interrupted and fully receipted failed calls, partial receipts, delayed actual cost/credit reconciliation, cache and reasoning accounting, duplicate receipts, memoized parent/child ownership, concurrent worker and project reservations, history-preserving adjustments, adaptive reservation scaling and blocking against unresolved exposure.

The preservation check in `docs/recovery/accounting-951a9baa/preservation-check.json` confirms the live run, project settings, tasks, reviews, plans, budgets, usage ledger, sources, evidence and project specification hash are unchanged. The real database has not received the accounting migration or any reconciliation adjustment.
