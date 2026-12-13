# CLI command reference

All IDs are UUIDs. Commands print JSON records for reliable copy/paste. Exit codes: 0 success, 2 invalid input/configuration, 1 dependency/database/provider failure. `--help` is available on every command. Error output deliberately excludes raw database/SDK messages that may contain secrets.

New research runs only through `pipeline run`. The strategic controller's commands (`run start/resume/pause/completion/diagnostics`, `review`, `plan`, `assessment`, `task add`, `budget show`) were retired in Phase F (see [the audit](deterministic-execution-audit.md#14-phase-f-retirement-of-the-strategic-controller)). Their historical records stay in the database and remain readable through `run status`, `export`, `run export-research`, `task list/show` and `budget summary`.

## Setup and checks

| Command | Purpose |
|---|---|
| `research-engine doctor [--profile NAME]` | Local dependency, configuration and database checks; no provider requests |
| `research-engine db init` / `db migrate` | Apply the application migrations (both are the same operation) |
| `research-engine models check [--profile NAME] [--catalogue] [--output FILE]` | Validate declared profiles, assignments and secret availability; `--catalogue` makes unpaid catalogue GETs, never inference |

## Projects, tasks and domains

| Command | Purpose |
|---|---|
| `research-engine project schema [--output PATH]` | Export the project manifest JSON Schema; no database or API calls |
| `research-engine project validate SPEC` | Validate a manifest and its background paths without importing |
| `research-engine project create --spec FILE.yaml` | Import objectives, seed tasks, hypotheses, proposed decisions and documents |
| `research-engine project create --name NAME --description TEXT` | Create an empty project |
| `research-engine project list` / `project show PROJECT` | Inspect projects |
| `research-engine task list PROJECT` / `task show PROJECT TASK` | Inspect tasks (seeded, investigation and historical) |
| `research-engine task domains PROJECT TASK --domain DOMAIN` | Replace a task's domain membership |
| `research-engine domain add PROJECT NAME` / `domain list PROJECT` | Manage project domains |

## Research execution

| Command | Purpose |
|---|---|
| `research-engine pipeline run BRIEF.yaml --allow-paid [--profile NAME] [--approve-model PROFILE]` | Run a factual investigation or programme from a brief; refuses without `--allow-paid`, and premium models need their own explicit approval |
| `research-engine pipeline run BRIEF.yaml --run-id RUN --allow-paid` | Resume an unfinished pipeline run under its recorded fingerprint |
| `research-engine run status RUN` | Status, settings, stop reason and timings |
| `research-engine run cancel RUN` | Cancel an unfinished run, including a programme waiting on a child. Unsettled calls are charged at their bounds; a driver still running stops before its next call |

## Dashboard

| Command | Purpose |
|---|---|
| `research-engine serve [--host 127.0.0.1] [--port 8000]` | Serve the dashboard API and the built frontend; see [the dashboard guide](dashboard.md) |
| `research-engine worker run [--once]` | Execute queued dashboard jobs, one at a time; never retries an interrupted job |

## Child investigations

| Command | Purpose |
|---|---|
| `research-engine investigation list PROJECT` / `investigation show TASK` | Inspect investigations, their executions and authorisations |
| `research-engine investigation approve TASK --usd AMOUNT` | Approve a proposed child and authorise one execution |
| `research-engine investigation authorise TASK --usd AMOUNT` | Authorise one more execution of a child |
| `research-engine investigation reject TASK` / `defer TASK` / `close TASK` / `reopen TASK` | Change an investigation's state |
| `research-engine investigation block TASK --reason awaiting_input\|access_blocked` | Block an investigation |

## Results and documents

| Command | Purpose |
|---|---|
| `research-engine run export-research RUN --output DIR [--redistribution]` | Historical runs of the retired controller: saved report, claims, evidence and receipts. For a pipeline run only receipts, configuration and spending (no report) |
| `research-engine export PROJECT --format markdown\|json --output FILE [--redistribution]` | Project register, history and usage snapshot |
| `research-engine documents list/history/show/events PROJECT ...` | Read living and historical project documents |
| `research-engine documents configure PROJECT --policy FILE.yaml` | Store project document definitions, templates and policies |
| `research-engine documents refresh PROJECT` / `milestone PROJECT --name --reason` / `retry PROJECT EVENT` | Re-render documents without model calls |

A pipeline run writes its report, dossier and (for a programme) summary to `ARE_ARTIFACT_DIR/pipeline/RUN.md`, `RUN.dossier.md` and `RUN.summary.md` when it ends. Exports are deterministic and never invoke a model. See [the documentation reference](documentation-workflow.md) for event and template behaviour.

## Expense and exposure accounting

- `budget summary PROJECT [--run-id RUN] [--details]`: confirmed costs, token and search estimates, unreconciled exposure, and run-only exposure across historical and pipeline usage. Pure reads.
- `budget adjust --file FILE`: previews an accounting revision of historical usage; changing records requires `--apply --approve-adjustment`. Original usage rows remain immutable.
- `budget provider-usage`, `budget reconcile-generation` and `budget reconcile-search`: delayed provider metadata reconciliation, without aggregate-to-task guesses.

The pipeline's own spending limits are enforced by its ledger at dispatch, not by these commands. The reconciliation commands cannot revise pipeline usage rows; see [the limits](budget-accounting.md#pipeline-runs-and-reconciliation-limits).
