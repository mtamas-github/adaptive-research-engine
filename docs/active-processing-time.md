# Active processing time limits

`limits.max_seconds` now limits **cumulative active processing time**, rather than total elapsed time since run creation. The Balanced limit remains **1,800 active seconds (30 minutes)**. Model timeouts, dollar budgets, maximum tasks/waves and initial-plan approval requirements are unchanged.

For example, 10 minutes of initial planning followed by 30 minutes reviewing the plan consumes **10 processing minutes**, leaving **20 processing minutes** when the driver resumes. Waiting after approval but before invoking `run resume` is also excluded.

## What counts

Planning, workers, verification, critical review, analysis, synthesis, retries/backoff and other engine work count while the driver is executing. Waiting for a provider response is active processing. Concurrent tasks share one run-wide clock; two workers running for two minutes consume approximately two processing minutes, not four.

The clock pauses at all persisted human-review boundaries, including initial-plan approval, later strategic/decision reviews and final completion approval. It also stops when the driver returns, fails, or exits gracefully. Manual pause remains cooperative: in-flight work counts until it reaches a safe boundary, then the idle interval is excluded. A run paused before its first invocation performs initial planning only after it resumes.

Per-model timeouts remain independent wall-clock limits for individual calls. Provider preflight and retry checks use the remaining **active** allowance. A full 900-second Director attempt still needs at least 900 active seconds available; a long human review cannot consume that allowance. The scheduling cap does not cancel every already-dispatched worker subprocess at the exact active-time boundary.

## Persistence and recovery

Migration `b48a6c902e11` adds two nullable fields to `research.runs`:

| Field | Meaning |
| --- | --- |
| `active_seconds` | Persisted cumulative processing seconds; null means historical timing was not measured |
| `active_started_at` | UTC marker for the current live checkpoint interval; null while idle or waiting |

New runs initialize at zero. A single clock runs under the existing run-driver advisory lock. It uses a monotonic clock during execution and checkpoints every five seconds. Approval pauses and graceful exits flush the measured total and clear the active marker. Restarting the driver continues the saved total rather than charging the intervening idle period.

If a process disappears between checkpoints, recovery retains the saved total and conservatively adds up to one five-second checkpoint tail, rather than charging the entire disconnected period. Diagnostics expose this approximation through `timing_recovery`; uncheckpointed crash intervals cannot be measured exactly. A clock checkpoint failure prevents subsequent model dispatch.

Historical terminal runs retain their original elapsed timestamps and have unknown active time. Existing active legacy runs initialize on resume from the union of measured operation intervals, so concurrent operations are not double-counted and historical approval gaps are excluded. Other unmeasured legacy processing remains explicitly unknown. Failed terminal runs remain non-resumable.

Downgrade refuses to discard measured processing history unless it has been explicitly exported and archived. The migration does not change project specifications, evidence, decisions, dollar balances, budget reservations or prior timestamps.

## Inspecting time

```sh
uv run research-engine run diagnostics RUN_ID
uv run research-engine run completion RUN_ID
```

Both commands expose `execution_limit_basis`, `active_processing_seconds`, `active_time_limit_seconds`, `remaining_active_seconds`, and `wall_elapsed_seconds`. Total elapsed time remains separate for visibility; the existing `duration_seconds` diagnostic retains its historical wall-time meaning. Raw `run status` also includes the persisted clock fields.

Apply the migration to another installation before running the updated driver:

```sh
uv run research-engine db migrate
```

No investigation needs to be started to apply or validate this change. The existing paid restart command and initial-plan approval gate remain the same.

## Verification

The complete unpaid suite passed **154 tests**, with the paid live test skipped. Final focused runtime/profile/mocked-smoke checks passed **37 tests**. Lint, formatting, strict typing, configuration checks and schema comparison passed. The disposable migration round-trip retained legacy records and protected measured clock history on downgrade. The real project's specification, settings, budgets and historical failed-run timestamps were verified unchanged; no real investigation was started.
