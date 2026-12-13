# Database schema

Evidence-first acquisition adds `AcquisitionDocument` (immutable source version,
raw/text/permission hashes and optional authorized original) and `SourcePassage`
(version, offsets, exact permitted text/hash), plus nullable `Evidence.passage_id`.
Migration `e01a48b7c531` preserves historical rows. The current schema has 34
application tables plus Alembic metadata. See [the acquisition contract and recovery
guide](evidence-first-acquisition.md) and [configuration JSON schema](schemas/acquisition.schema.json).

Application schema: `research`. Checkpoint schema: `checkpoints`. Every application record includes UUID, creation/update timestamps, version and JSON provenance. Child records include project ID and a unique `(project_id,id)` pair. Every relational child reference includes project ID in its foreign key, preventing cross-project references even if a caller bypasses repositories. This is relational isolation, not multi-user authorization; deploy separate credentials/databases or add RLS before exposing an API to untrusted tenants.

| Model / table | Contents and constraints |
|---|---|
| ResearchProject / projects | Unique name, description, status, project document references |
| ResearchObjective / objectives | Objective text, acceptance criteria and unresolved status |
| ResearchDomain / domains | Open coverage categories; report existence does not complete a domain |
| ResearchQuestion / questions | Canonical text hash, jurisdiction and resolution status; unique key per project |
| ResearchTask / tasks | Question/objective/decision/parent references; priority, information value, estimate, depth, attempts, reason, criteria, errors and provenance; unique canonical key |
| ResearchTaskDomain / task_domains | Many-to-many task/domain membership with project-scoped foreign keys; follow-ups inherit membership |
| ProjectDocument / project_documents | Stable document type/level/scope identity, task/domain references and unique project/type/scope |
| DocumentRevision / document_revisions | Immutable numbered revisions, input/template hashes, dependency manifest and Markdown/JSON artifact references; unique document/revision and document/event |
| DocumentationEvent / documentation_events | Transactional task/wave/milestone outbox, idempotency key, retry status and sanitized failures |
| ResearchTaskDependency / task_dependencies | Directed prerequisite edges; no self-edge or duplicate edge; transactionally checked for cycles |
| ResearchRun / runs | Immutable configuration snapshot/hash, mode, waves, status, timing and stop reason; one active driver run per project; the executing driver (`owner`) and its lease (`owner_heartbeat_at`, `owner_expires_at`, migration `8d4f2b6a1c37`) |
| AgentExecution / agent_executions | Unique `(run_id,operation_key)` receipt; started/completed/failed, prompt hash, provider/model, bounded retries, output reference and metadata |
| Source / sources | Original/canonical URL, publisher/title, dates, jurisdiction/category, hash, snapshot location, retrieval/verification status and licensing constraints; unique project canonical URL |
| SourceDocument / source_documents | Immutable source versions by content hash, external location, size and media type |
| Claim / claims | Atomic text, direct/inference/assertion kind, jurisdiction/time/units, scope rationale and supported/disputed/unsupported status |
| Evidence / evidence | Claim/source/document references, exact locator/excerpt, independent supporting/opposing stance and verification status |
| Finding / findings | Task/claim-linked historical finding, status and details; unique task/claim pair |
| Assumption / assumptions | Imported or extracted hypotheses, explicitly unverified |
| Contradiction / contradictions | Conflicts, both-side evidence references and originating task |
| Risk / risks | Statement, unresolved tests, impact/mitigation/owner in details |
| Opportunity / opportunities | Statement, provenance and structured details |
| Decision / decisions | Logical key, immutable recommendation per version, alternatives, criteria, milestones, roadmap diff and approval state; unique project/key/version |
| DecisionEvidence / decision_evidence | Explicit supporting/opposing evidence relation; unique decision/evidence/stance |
| HumanReview / human_reviews | Unique run/review key, reason, findings, both-side evidence, actions, unresolved questions and human resolution |
| ResearchBudget / budgets | Project/run/task scope, allocation, committed spend and outstanding reservations; unique project/scope/entity |
| UsageRecord / usage | Idempotent settlement per run/operation; tokens, provider, model, estimated/reported cost and worker/agent components |
| Artifact / artifacts | Generated report/result/import receipt references, hashes and provenance; distinct from source snapshots |
| AuditEvent / audit_events | Actors, run/task references, creation/merge/fallback/failure/control/review events |

Large worker reports/context and original source bodies are outside SQL. AgentExecution stores their hashes/locations. Evidence excerpts remain in SQL because they are the auditable claim passages. For originals without permission to retain snapshots, the hash and access metadata are retained but `document_id` may be empty; independently reproducing the exact source version then depends on source availability.

The initial migration contains explicit DDL rather than importing mutable ORM definitions. Future migrations must preserve append-only knowledge and decision history. Source snapshots are keyed by content hash; a changed document creates a new SourceDocument while existing Evidence keeps its original document reference.

Repository transactions lock the project while modifying the task graph, and lock budgets in a stable order before reserving/settling. Database uniqueness is the final guard against duplicates. DAG cycles require application transactions rather than a recursive SQL check constraint; all dependency writes should use TaskRepository.

The additive documentation migration backfills legacy tasks into General and enforces unique project/domain names. Read [documentation workflow](documentation-workflow.md) before configuring templates, selecting scopes or recovering a failed render. Research records remain committed when a document event fails.

## Strategic planning records

Migration `9d2b708c1a44` adds `investigation_plans` (project-versioned initial/wave outputs, full-input artifact references, packed contexts and application rationale), `research_assessments` (immutable criterion-backed task/objective/decision/deliverable coverage history), and `task_revisions` (before/after task and dependency snapshots). Project-scoped composite foreign keys and unique event keys prevent cross-project references and duplicate application. Task scheduling supports `deferred`. Planning/synthesis usage has nullable task IDs and reserves project/run budgets without inventing worker tasks.

There are 31 application tables plus Alembic metadata. Existing records survive upgrade. Downgrade intentionally refuses to discard new planning/history/standalone usage or deferred tasks; archive explicitly first. See [project schema and operation](planning-and-strategy.md).

## Active-time migration

Migration `b48a6c902e11` adds nullable `runs.active_seconds` and `runs.active_started_at`, with nonnegative/finite timing constraints. Legacy terminal rows retain null (unknown) active time and unchanged historical timestamps. New runs start with zero accumulated seconds. Downgrade protects recorded timing history. See [clock semantics and recovery](active-processing-time.md).
