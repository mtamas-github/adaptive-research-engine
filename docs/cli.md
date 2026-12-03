# CLI command reference

All IDs are UUIDs. Commands print JSON records for reliable copy/paste. Exit codes: 0 success, 2 invalid input/configuration, 1 dependency/database/provider failure. `--help` is available on every command. Error output deliberately excludes raw database/SDK messages that may contain secrets.

| Command | Purpose |
|---|---|
| `research-engine doctor` | Local dependency/configuration/database/schema checks; no provider requests |
| `research-engine db init` | Apply Alembic migration and initialize PostgreSQL checkpointer |
| `research-engine db migrate` | Apply application migrations |
| `research-engine models check` | Validate declared profiles, assignments and secret availability |
| `research-engine models check --connect` | Explicit $5 two-provider paid smoke alias (not a loop over every agent) |
| `research-engine project create --name NAME --description TEXT` | Create an independent project |
| `research-engine project create --spec FILE.yaml` | Import objectives, seed tasks, hypotheses, proposed decisions and documents |
| `research-engine project list` | List projects |
| `research-engine project show PROJECT` | Inspect project metadata |
| `research-engine task add PROJECT QUESTION --priority 75 --cost 1 --criteria TEXT` | Add/deduplicate a task |
| `research-engine task add PROJECT QUESTION --depends-on TASK` | Add explicit prerequisites; option is repeatable |
| `research-engine task list PROJECT` | Inspect task status, attempts and provenance |
| `research-engine task show PROJECT TASK` | Inspect one task within its project |
| `research-engine run start PROJECT --synthetic` | Deterministic fixture run, no paid calls |
| `research-engine run start PROJECT --synthetic --human-review` | Synthetic interruption/approval demonstration |
| `research-engine run start PROJECT` | Explicit live research with configured providers |
| `research-engine run status RUN` | Status, settings, stop reason and timings |
| `research-engine run resume RUN` | Recover using saved settings and checkpoints |
| `research-engine run pause RUN` | Cooperatively pause at a task boundary |
| `research-engine run cancel RUN` | Cancel and settle in-flight allocations conservatively |
| `research-engine review list PROJECT` | Pending and resolved human requests |
| `research-engine review resolve REVIEW approved --note TEXT` | Explicit approval |
| `research-engine review resolve REVIEW rejected --note TEXT` | Reject and stop |
| `research-engine review resolve REVIEW modified --note TEXT --modification TEXT` | Save human-modified approved decision version |
| `research-engine review resolve REVIEW investigate --note TEXT --investigation QUESTION` | Request further investigation |
| `research-engine budget show PROJECT` | Allocations, commitments and outstanding reservations |
| `research-engine export PROJECT --format markdown --output FILE.md` | Consolidated evidence-linked report |
| `research-engine export PROJECT --format json --output FILE.json` | Complete project register, history and usage snapshot |

Exports include task results/references, sources, documents, evidence, claims, findings, assumptions, contradictions, risks, opportunities, decisions, unresolved questions, execution history, review/audit history and separate estimated/reported cost summaries. Worker report/context files are referenced by Artifact records. Exporting is deterministic and does not invoke synthesis or another paid model.

## Profile, catalogue and smoke controls

`doctor --profile NAME`, `models check --profile NAME` and `run start PROJECT --profile NAME` select economy/balanced/deep. `models check --catalogue` verifies availability/prices/parameters using unpaid catalogue and documentation GET requests; optional `--output FILE.json` saves sanitized verification metadata.

`smoke plan --stage connectivity|retrieval --profile NAME --budget-usd AMOUNT` prints an unpaid plan. `smoke run` requires both `--allow-paid` and `--budget-usd`; connectivity has a $5 ceiling and retrieval a $10 ceiling. See [the smoke guide](model-profiles.md) before invoking either.

`run start` and `run resume` accept repeatable `--approve-model PROFILE` for explicit invocation-level premium approval. No model is automatically reassigned by this flag.

## Documents and domains

- `domain add PROJECT NAME` and `domain list PROJECT` manage project domains.
- `task add PROJECT QUESTION --domain DOMAIN` supports repeated domain assignments; `task domains PROJECT TASK --domain DOMAIN` replaces membership.
- `documents list PROJECT` shows logical documents and latest revisions.
- `documents history PROJECT DOCUMENT` lists historical revision metadata.
- `documents show PROJECT DOCUMENT --revision N --format markdown|json --output FILE` reads verified historical artifact bytes.
- `documents configure PROJECT --policy FILE.yaml` validates and stores project-specific definitions/templates/policies.
- `documents refresh PROJECT` updates only changed eligible documents without any model calls.
- `documents milestone PROJECT --name NAME --reason TEXT` records a meaningful research checkpoint and generates affected strategic documents.
- `documents events PROJECT` and `documents retry PROJECT EVENT` inspect/recover durable render events.

See [the documentation reference](documentation-workflow.md) for event and template behavior.

## Plans, assessments and project schema

- `project schema [--output PATH]`: export manifest JSON Schema without a database or API call.
- `project validate SPEC`: validate manifest and background paths without importing or running research.
- `plan list PROJECT_ID` / `plan show PROJECT_ID PLAN_ID`: inspect versioned plans, contexts, changes and rationale.
- `assessment list PROJECT_ID`: inspect persisted evidence coverage and reopening history.
- `run completion RUN_ID`: distinguish driver termination from satisfied investigation, including remaining gaps.
- `review resolve REVIEW_ID approved --note TEXT`: approve a held initial plan or material strategic change; it does not automatically approve unrelated business decisions.

The [objective-led start guide](planning-and-strategy.md#preparing-and-starting-a-real-project) gives a complete broad-objective workflow. Starting a live run is paid; validation/import/inspection are unpaid.

## Failure diagnosis

`run diagnostics RUN_ID` is read-only and reports the recorded Director profile, actionable terminal cause, per-attempt diagnostics when available, exact-request artifact references, estimated versus reported usage, live reservation balances and the restart command. Historical runs explicitly identify missing first-attempt diagnostics. `run start` exits nonzero on a failed planning stage rather than reporting only `planning_failed`. Terminal failed runs cannot resume; a replacement run preserves the project's existing spent budget and approval gates.

## Active time and total elapsed time

`run diagnostics RUN_ID` and `run completion RUN_ID` show the active allowance used/remaining and total elapsed time separately. Approval waiting and gaps between CLI invocations do not consume `limits.max_seconds`. `run status` includes persisted `active_seconds` and `active_started_at`. Apply `db migrate` for the clock columns before using the updated driver. See [timing details](active-processing-time.md).

## Unpaid recovery and accounting controls

- `budget reconcile RUN` reads operation receipts and reports provider-reported known components, estimates, conservative allocations, reservations and unknown expenditure separately. It never refunds or edits historical charges.
- `plan repair REJECTED_PLAN --file PROPOSAL.yaml --note TEXT --validate-only` validates a replacement in a rollback savepoint. Omit `--validate-only` to submit a proposed replacement for explicit human review, without model calls. The original plan remains rejected, and at most three submitted repairs are accepted per original plan. Invalid transitions and dependency cycles cannot be approved. The input is the `StrategicPlan` schema; `task_changes.action=retry` creates a new execution identity preserving the original question, requirements, history and costs. New questions support replacement/decomposition; pending dependencies may reference their keys. Failed/blocked questions may be deferred.
- `review resolve REVIEW investigate --investigation-task-id TASK --note TEXT` requests an existing pending project investigation without creating a duplicate or approving proposed decisions.
- `run configure-recovery RUN --profile comprehensive --note TEXT` changes an idle review/paused run's technical configuration with an audit trail. It preserves project policy, active time already consumed and monetary limits. `comprehensive` is opt-in: Balanced research quality, 1,800-second worker deadline and 7,200-second active allowance; individual worker models use dedicated Sol/Luna aliases with 600-second request timeouts and no automatic retries. The Director remains Sol/high with 900 seconds. Default Balanced stays unchanged.
- `budget set-limit RUN --scope project|run --limit-usd AMOUNT --approve-increase --note TEXT` records an explicitly authorized absolute budget ceiling. Spent and reserved amounts remain unchanged. This command does not resume the run or itself incur provider charges.

None of these commands resumes paid execution. Resolve pending human reviews and obtain explicit spending approval before `run resume`. See [the first-wave incident and exact recovery procedure](incidents/951a9baa-first-wave.md).

## Expense and exposure accounting

Use `budget summary PROJECT [--run-id RUN] [--details]` for confirmed costs, token and search estimates, unreconciled exposure, contingency, active reservations and effective available budget. `budget show` retains the raw historical counters; its `spent` field represents settled exposure, rather than an invoice total.

`budget prepare-recovery PROJECT RUN --profile comprehensive --output DIRECTORY` writes a before/after preview and unapplied adjustment YAML. `budget adjust --file FILE` previews an adjustment; changing financial records additionally requires `--apply --approve-adjustment`. Original usage rows remain immutable. `budget provider-usage`, `budget reconcile-generation` and `budget reconcile-search` support delayed provider metadata reconciliation without aggregate-to-task guesses. See [budget formulas, provider permissions, current recovery calculations and exact commands](budget-accounting.md). The previous $50 recovery example is superseded: the prepared accounting adjustment and adaptive reservations fit the existing $25 ceiling, conditional on explicit approval.
