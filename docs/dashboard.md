# Research management dashboard

A local web interface over the same engine the CLI uses. It reads projects, investigations, evidence, documents, runs and recorded resource use. It also lets a person plan investigations and submit bounded executions to a worker. It adds no research controller. Each execution is one `pipeline.loop.run` with a frozen brief, its own caps and the existing ledger, lease and cancellation paths.

## Running it

```bash
make frontend-install        # once: frontend dependencies
make frontend-build          # builds frontend/dist
make dashboard               # API and built frontend on http://127.0.0.1:8000
make worker                  # executes queued jobs, one at a time
```

For frontend development, run `make dashboard` and `make dashboard-dev` together. The Vite server on `127.0.0.1:5173` proxies `/api` to `API_URL` (default `http://127.0.0.1:8000`). `make frontend-types` regenerates `frontend/src/api/schema.d.ts` from the running API's OpenAPI document. The interactive API reference is at `/api/docs`.

The API reads the usual settings (`ARE_DATABASE_URL`, `ARE_CONFIG_DIR`, `ARE_ARTIFACT_DIR`, `ARE_STORAGE_DIR`, `ARE_EXECUTION_PROFILE`). Point them at an installation kept outside this repository. Confidential briefs, permissions and business data never belong in Git.

### Docker Compose

```bash
docker compose --profile dashboard up -d --build
```

This starts `api` (port `127.0.0.1:${DASHBOARD_PORT:-8000}`) and `worker` next to the existing `postgres` service. Plain `docker compose up` and `make db-up` still start only PostgreSQL. Set these on the host to point the services at an installation:

- `DASHBOARD_DATABASE`: database name (default `research`).
- `DASHBOARD_CONFIG_DIR`: configuration directory, mounted read-only.
- `DASHBOARD_ARTIFACT_DIR`: run artifacts.
- `DASHBOARD_STORAGE_DIR`: document storage.
- `DASHBOARD_ENV_FILE`: provider credentials for the worker (default `.env`).

Containers never run migrations. Back up first, then apply them deliberately with `research-engine db upgrade`. The System page shows when the schema and the code disagree.

## Safeguards

- **Local by default.** Servers bind to `127.0.0.1`. Set `ARE_API_TOKEN` to require a bearer token; the browser keeps it only for the tab.
- **Cross-site writes refused.** A write must be a JSON request from the same origin or an origin in `ARE_API_ORIGINS`.
- **No secrets exposed.** No API key, password or token is returned by the API.
- **Inert untrusted text.** Reports, model output and source passages are rendered as Markdown without raw HTML. Only `http(s)` and `mailto` links are kept, and they open with `noopener noreferrer`.
- **No provider calls in requests.** Reads never call a provider. Commands validate, persist and queue. Only the worker executes, and only one job at a time.
- **Explicit spending authority.** Plan approval never authorises spending. Every paid submission needs explicit paid authority, a visible cap and approval of any model profile marked `requires_approval`.
- **No duplicates.** Each submission carries an idempotency key, so a repeated click returns the same job.
- **One active research job per project.** A project also may not have an unfinished run.
- **No automatic retries.** A job whose worker disappears becomes `interrupted` and waits for a person.

## Plans

A plan is a sequence of revisions stored in `research.plans`. A revision is `draft`, `approved`, `superseded` or `discarded`, and at most one revision per project is approved.

- **Drafts are editable.** Saving validates the draft.
- **Blockers prevent approval.** A plan is blocked if it has no active investigation, duplicate keys, unknown or circular dependencies, or empty or duplicate criteria. Widening a host beyond the project's permitted hosts, an unknown model profile, or a brief the pipeline rejects also blocks it.
- **Warnings inform without blocking.** Examples are many criteria, similar questions, caps above the envelope, and scope differences from the project.
- **Approval** supersedes the previous approved revision and marks proposed investigations approved. It records a `plan_approved` audit event and dispatches nothing.
- **Approved revisions are read-only.** "New revision from this" copies one into a new draft.

Each plan investigation becomes a standalone pipeline brief, which can be exported as YAML for `research-engine pipeline run`. Its question, criteria, jurisdiction and languages form its identity. This is the same identity `pipeline run` uses, so dashboard and CLI executions of one investigation share their history. Limits, mode and models are not part of the identity.

An investigation may run when four conditions hold:

- its revision and the investigation are approved;
- every prerequisite is met: its coverage is `sufficient`, or a person accepted it as a prerequisite (a recorded `prerequisite_accepted` event);
- no job for it is queued or running;
- its lifecycle allows another execution.

### AI pre-planning

AI pre-planning is optional and bounded. One metered planner call, capped at $5, proposes investigations from the project objective, existing investigations and open gaps. It is recorded as a short `planning` run, so it appears in run history and resources. Its result is merged into the draft as `proposed` items for a person to edit. It never researches, produces findings or approves anything. It is refused while the project has an unfinished research run.

## Jobs and the worker

Jobs (`research.jobs`) have a kind (`execute`, `resume`, `plan` or `sequence`) and a state: `queued`, `running`, `completed`, `failed`, `cancelled`, `interrupted` or `paused`.

The worker claims the oldest queued job, plan drafting first, and only when no research job is running. The job's owner is also the run's owner, so the repository's lease, fencing and interrupted-dispatch accounting apply unchanged. The worker's heartbeat renews both leases.

- **Cancel.** Cancelling a queued job dispatches nothing. Cancelling a running job uses the `run cancel` path. Unsettled calls are charged at their bounds, and the driver stops before its next call.
- **Resume.** An interrupted run started from the dashboard can be resumed as the same run with its stored brief, under fresh authority. A run started from the CLI shows the `pipeline run BRIEF.yaml --run-id RUN --allow-paid` command instead.
- **Run again.** An investigation started from the dashboard can be run again with new limits. That is a new run of the same investigation, starting from its recorded evidence and gaps.

### Sequential plan execution

"Execute plan sequentially" requires an aggregate cap and paid authority, and records a `plan_execution_authorised` event. It submits eligible approved investigations one at a time, in plan order. It pauses when any of these happens:

- an execution fails, is cancelled or is interrupted;
- the revision stops being the approved one;
- the next investigation is not eligible, for example an unmet prerequisite;
- the next investigation's cap would exceed what remains of the aggregate cap.

Continuing needs fresh authority. The aggregate cap may be raised, never below what is already committed. The sequence never retries an investigation.

## What the views show

- **Overview** shows linked project totals, a research pipeline, activity by stage, criterion coverage, the five latest runs and outstanding research. Use the activity selector to compare investigation lifecycles, criteria, gap states or agent dispatches. Hide the charts to focus on recorded answers, current work and follow-ups. Findings, criteria and gaps expand independently. The browser tab remembers display choices and filters for each view.
- **Plan** shows the investigations and dependencies of the selected revision. Expand an investigation to see its criteria. When a plan item has a linked investigation, each matching criterion can show its recorded gaps and cited evidence.
- **Investigations:** lifecycle, coverage and execution state are shown as separate badges, never as a combined progress figure. Criteria come from each criterion's latest `round_assessed` event. Gaps come from the latest research plan.
- **Knowledge:** findings, with each claim's evidence, passage, source, verifier verdict and the run that found it. Also sources, gaps, and recorded contradictions and assumptions.
- **Documents:** grouped by investigation, then execution (newest first): executive summary, detailed research report and technical dossier, plus programme summaries. Planning runs and earlier-controller records are grouped separately. Files are resolved on the server inside the artifact directory.
- **Run history and run detail:** model calls with bounds, costs and stored responses, plus searches, audit events, children, files and jobs.
- **Resources:** recorded usage only, each usage row counted once. It is broken down by provider, model, agent, run kind, run and investigation. Programme totals include children by lineage. The ledger's financial summary is shown for reconciliation.
- **Consolidation:** a deterministic inventory across investigations. The pipeline's synthesis covers one investigation or programme at a time, so no cross-investigation narrative is generated. People record their own assessment notes, which are attributed audit events.
- **Review inbox:** proposals, blocked and ready-to-close investigations, interrupted runs and jobs, paused plan executions, integrity reviews, and denied or unreadable sources. Access restrictions are shown, never bypassed.

## Reading the charts

The dashboard uses the same measures for every project. The charts read existing records without generating summaries or submitting work.

- **Pipeline** counts investigations, completed searches, fetch attempts, claims, verified evidence records, assessed criteria and available research reports. These stages have different units. A claim can have multiple evidence records. Source documents count recorded acquisition versions, including versions with retention restrictions.
- **Coverage** divides the count of answered criteria by the investigation’s full criterion count. Partial criteria have their own segment. The remaining segment includes unanswered and unassessed criteria. Lifecycle and execution state are independent of coverage.
- **Open plan gaps** include all outstanding items in the latest saved plans, including blocked and exhausted items. The closed count covers only resolutions retained in those plans. A reopened gap takes precedence over an earlier resolution. Gaps listed under a criterion come from its latest assessment.
- **Evidence growth** in Knowledge groups records by their creation date in UTC. The verified series uses current verdicts for those records. It cannot reconstruct the date of each verdict. The daily table provides the exact cumulative totals.
- **Resource charts** distinguish dispatch attempts from recorded spend. The investigation chart shows own spend. The table also shows child costs and programme totals.

## Names

An investigation is shown by a short title where one exists, with its full question on its detail page.

- **Set by a person:** "Add a short title" on the investigation page. It is stored with the investigation and recorded as an `investigation_titled` audit event. It is display-only: not part of the investigation's identity or its briefs.
- **From the plan:** otherwise, the title of the plan investigation with the same identity.
- **Derived:** otherwise, the question's opening sentence when it is short and more text follows.

Criteria are shown by their opening sentence (criteria are written as "Short heading. Full description ..."), with the full text one click away.

## Projects set up from the command line

Older projects created with `pipeline run` briefs show some things differently. The overview explains each; nothing is changed automatically.

- **No objective or background.** Command-line briefs carry a question and criteria only. Fill these in under Configuration if wanted.
- **No approved plan.** Command-line investigations run outside plans. A plan is needed only to submit new investigations from the dashboard.
- **Adopted executions.** Runs a programme brief adopted (its `adopt` list) do not name the investigation in their own settings. The investigation records them in its `executions`, and the dashboard counts them there, marked "adopted", in investigations, documents, runs and resources.
- **Acquisition permissions.** A brief may name its own reviewed `permissions_file`, which replaces the installation's rules for that run. Dashboard submissions use the project's own permissions file (Configuration → Reviewed permissions file), falling back to the installation's rules. Configuration shows which rules apply, the file the recorded brief names, and offers to fill it in; nothing is saved until a person saves the workspace.

## Tests

`tests/pipeline/test_dashboard_api.py` and `tests/pipeline/test_dashboard_worker.py` exercise the API and the worker against the disposable test database, with boundary fakes passed through `Deps`. `frontend/src/test` holds component tests (`make frontend-check`). These tests check contracts and the job lifecycle. They are not evidence of live model behaviour.
