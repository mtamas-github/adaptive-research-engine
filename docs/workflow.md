# Workflow, states and recovery

The StateGraph runs `load/initial plan -> gate -> schedule -> execute/wave plan -> gate -> schedule`, eventually `finish`. These nodes implement the logical stages in the specification: load objectives/knowledge, evaluate questions, prioritize, check dependencies and budgets, execute concurrently, collect originals/reports, extract, verify, identify gaps/contradictions, independently critique, generate follow-ups, propose decision implications, recalculate and continue/pause/stop.

A graph checkpoint stores only project/run/task IDs and routing fields. Each research task has separate durable receipts for its worker, extractor, individual verifications, critic and analyst. Initial/wave Director plans and optional milestone synthesis have standalone run-scoped receipts and budgets. Parallel tasks share a wave barrier; each commits its own receipts. A process advisory lock prevents concurrent drivers for the same run. The database also permits only one active run per project.

## Transitions

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> deferred: validated strategy change
  deferred --> pending: validated reopening
  completed --> pending: new investigation epoch
  pending --> running: dependencies and budget pass
  pending --> blocked: deterministic blocker
  pending --> cancelled: human cancellation
  running --> completed: validated pipeline commits
  running --> failed: recoverable attempt failure
  running --> blocked: missing sources / retry exhaustion / uncertain call
  running --> cancelled: human cancellation
  failed --> running: bounded retry and fresh reservation
  failed --> cancelled
  blocked --> pending: explicit administrative recovery
  blocked --> cancelled: human resolution
```

Run states are created, running, paused, review, completed, cancelled and failed. `completed` means the bounded investigation stopped; inspect `stop_reason` and unresolved questions before treating objectives as satisfied. Execution limits, budget exhaustion and no eligible tasks are valid stopping conditions and can leave unresolved work.

Task eligibility is deterministic: prerequisites must be completed, attempts and depth must be in range, capacity must be available, and all three budget scopes must permit the reservation. Higher priority and information value increase score; estimated cost decreases it. AI proposes priorities and questions; it cannot bypass these gates.

Follow-ups are canonicalized and compared with existing task text before insertion. New tasks inherit discovery depth and depend on their originating task, plus validated explicit prerequisites. A contradiction creates a targeted task even when a model does not propose one. Question creation, dependencies and parent task completion commit together. Default duplicate matching is normalized hash plus configurable text similarity; conceptual paraphrases still require Director/human review.

## Recovery guarantees

- A completed operation receipt returns the saved output without another external API call.
- Findings commit transactionally and carry a per-task knowledge marker, preventing duplicates after a crash between extraction and critical review.
- A crash after dispatch but before saving a receipt is inherently ambiguous. The engine blocks the task and requests human investigation. It cannot guarantee exactly-once external billing without provider idempotency support.
- Known failures use bounded retries and exponential backoff. The previous attempt is conservatively charged; a new attempt needs a new reservation within task/project/run ceilings.
- Source verification fetches may repeat on recovery if their originals were not retained; these are bounded read requests, not paid model calls.
- Resume uses the run's persisted model/policy settings. Referenced artifacts and documents must remain available at their configured locations.

## Human gate

Human requests include rationale, current findings, supporting/opposing evidence, proposed decision/roadmap changes and unresolved questions. Material decision proposals always trigger review, even if routine per-task review is disabled. `interrupt` is confined to review boundaries (the gate node and optional final completion review); it never wraps paid calls. Resolutions are saved before `run resume` consumes the LangGraph interrupt.

Approval permits continuation and explicitly approves proposed decisions. Rejection cancels the investigation. Modification creates an approved human-authored version while retaining the proposal and its evidence links. `investigate` adds a human question and leaves strategic proposals unapproved. Uncertain calls can only be rejected or replaced with an explicit investigation, never automatically declared successful.

Pause is cooperative at a task boundary. Cancel prevents further calls and conservatively settles in-flight reservations; a provider call already dispatched may still finish. Neither operation can undo already incurred external expenditure. A duration limit is checked before new paid operations and scheduling; the GPT Researcher subprocess has its own timeout.

## Documentation boundaries

Task completion commits a documentation event atomically with the task. The driver drains task events after completion and wave events at the barrier. Decision resolution queues a strategic checkpoint, and run completion queues a research checkpoint. These stages render persisted data without model calls, and input hashes skip unaffected scopes. File/template failures retain research results and external receipts; only the documentation event is retried. See [documentation workflow](documentation-workflow.md) for historical versions, project policies and recovery commands.

## Strategic lifecycle

Initial and wave Director plans now surround task execution. Broad objectives require initial planning by default. Each plan applies validated DAG/backlog changes transactionally; objective additions and approved-decision reconsideration require human approval. Evidence coverage states are separate from task execution statuses. See [planning and strategy](planning-and-strategy.md) for inputs, policy, acceptance and stopping semantics.

## Persistent processing clock

One run-wide monotonic clock counts processing across parallel workers and all workflow phases. It flushes and pauses before every human interrupt, including final completion review, and resumes with the next driver invocation. Five-second SQL checkpoints preserve accumulated time across restarts. Total elapsed timestamps remain independent. A paused initial run returns to planning on resume before any worker dispatch. See [active processing time](active-processing-time.md).
