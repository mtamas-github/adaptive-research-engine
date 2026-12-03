# Reporting and documentation workflow

## Review findings and implemented changes

The previous implementation saved raw GPT Researcher result JSON and exposed manually generated project Markdown/JSON exports. It had no logical document register, document revision records, task-to-domain relationships, wave maintenance events or selective regeneration. It invoked the paid Synthesis agent after every task, even when no strategic milestone had occurred.

The implementation now maintains three document levels. All render from persisted records and use a deterministic extractive renderer: **document generation makes no model, search or retrieval calls**. The per-task Synthesis call is removed. A configured Synthesis model remains available through the provider interface, but this automated documentation workflow does not invoke it. Strategic documents consolidate the decision/evidence register at configured milestones; they are not newly invented model narratives. Adding a generative narrative writer later would require explicit paid authorization, budget reservations, output validation and the same milestone gate.

| Level | Identity | Default update boundary | Contents |
|---|---|---|---|
| Investigation report | document type + task UUID | Completed investigation; refresh only when dependencies change | Findings, original evidence passages, opposing evidence, assumptions, questions, decisions, completion criteria, execution/cost records and raw worker-output reference |
| Domain living document | document type + domain UUID | Each completed research wave | Consolidated domain findings, uncertainty, contradictions, proposals and human decisions |
| Strategic document | document type + project UUID | Decision proposal, human decision resolution, run completion or explicit research milestone | Project decision/evidence register, alternatives, recommendations, approved/historical decisions, risks, gaps and research stopping conditions |

Each identity has an ordered immutable revision history. “Living” means the logical document's latest revision advances; prior Markdown/JSON files remain readable. A research stop caused by budget, missing eligibility or execution limits is presented with unresolved questions and is not labeled proof that objectives are complete.

## Configuration and project scope

Global defaults are in `config/documentation.yaml`. Projects override any subset through their manifest's `documentation` key or:

```sh
uv run research-engine documents configure PROJECT_UUID --policy examples/documentation-policy.yaml
uv run research-engine documents refresh PROJECT_UUID
```

The override merges into the defaults. It is validated before saving. No model configuration changes are required for templates or documentation policy. A configuration change itself does not rewrite historical documents; the next refresh or eligible workflow event generates only changed types/scopes.

Policy fields:

| Field | Meaning |
|---|---|
| `enabled` | Enable/disable automatic generation; retained revisions are never deleted |
| `default_domain` | Project-specific fallback name for unclassified tasks (default General) |
| `document_types` | Named document definitions; custom keys create additional document types |
| `templates` | Inline named Jinja templates; `standard` is a packaged generic template |
| `strategic_milestones` | Allowed decision_proposed, decision_resolved, run_completed and manual milestones |
| `strategic_wave_interval` | Optional meaningful wave checkpoint interval; 0 disables periodic strategic generation |
| `max_render_attempts` | Bounded per-event attempts before explicit recovery is required |

Each document definition supports:

- `level`: investigation, domain or strategic.
- `title`: Jinja title template.
- `template`: standard or a project-defined template name.
- `sections`: selected categories described below.
- `triggers`: task_completed, wave_completed, decision_milestone, research_milestone or manual.
- `domains`: optional domain-name selector; empty means all applicable scopes. Strategic types may consolidate only selected domains while retaining necessary cross-domain citation/decision evidence.
- `enabled`: disable this type without removing its history.

Strategic definitions reject direct task_completed/wave_completed triggers. Use a named milestone or an explicitly configured strategic_wave_interval. This prevents ordinary individual task completion from accidentally becoming a strategic generation policy.

Available sections: verified_facts, inferences, unsupported_claims, assumptions, recommendations, contradictions, approved_decisions, decision_history, risks, opportunities, open_questions, investigation, execution and milestones. Investigation/execution are included in detailed reports by default; domain/strategic defaults omit per-task execution noise. Milestone/run stopping information is included in the strategic default.

See `examples/documentation-project.yaml` for a generic two-domain manifest and `examples/documentation-policy.yaml` for a custom template and additional risk/uncertainty register. These examples contain only synthetic component questions, with no agricultural document structure.

## Domain membership

Tasks can belong to multiple project domains. Domain foreign keys include project ID, so records cannot cross projects. New follow-ups inherit their parent's domains. A duplicate investigation can be shared with another domain instead of paying to execute it again. Unresolved extracted questions retain all originating task scopes rather than only the first owner.

```sh
uv run research-engine domain add PROJECT_UUID "Capabilities"
uv run research-engine domain list PROJECT_UUID
uv run research-engine task add PROJECT_UUID "A user-defined question" --domain DOMAIN_UUID
# Repeat --domain for multiple domains. Replace membership explicitly:
uv run research-engine task domains PROJECT_UUID TASK_UUID --domain DOMAIN_UUID
```

The additive migration places legacy tasks in a generic General domain. It preserves existing tasks, findings, evidence, decisions and raw artifacts. Existing duplicate domain names within a project must be resolved before adding the new uniqueness constraint; the migration does not silently discard domain records. New projects can declare domains before their seed tasks. Coverage domains are not automatically marked complete because a document exists.

## Grounding and classification

The renderer reads a consistent PostgreSQL snapshot. It does not use a worker's generated prose as verified evidence. A fact requires a direct, supported persisted claim/finding, matching claim/finding text, verified supporting evidence and no verified opposing evidence. Inferences/conditional findings, unsupported assertions and assumptions remain explicitly separate.

Recommendations are distinct from approved human decisions. A decision is presented as human-approved only when its approved status has a matching approved/modified HumanReview resolution with a recorded actor. Merely setting a decision's status to approved without that provenance does not qualify. Earlier, rejected and superseded recommendation versions remain available.

Every displayed evidence reference resolves to a persisted Evidence/Claim/Source record in the project. Citations include exact passage locator/excerpt, stance, verification/access status, original document UUID and content hash where retained. Cross-domain decision evidence is included when needed to preserve both sides of an affected decision. Missing/cross-project evidence IDs cause explicit generation failure.

New evidence records retain the original retrieval content hash even when preservation permission does not allow saving the full source body. A retained SourceDocument version is preferred over mutable current source metadata. Legacy evidence without either a document version or original hash is displayed with an unavailable hash rather than inventing a historical one.

Raw worker result files remain separate and are linked in detailed reports as **unverified narrative**, with content hashes. Original documents remain in the source document store; generated Markdown/JSON uses the artifact store.

## Templates and version manifests

Templates receive only presentation data: `title`, `project` (id/name/description), `scope` (level/id/name), `sections` (name/label/entries), and `citations`. Entries contain record kind/UUID, escaped display text, original text, status, notes and evidence IDs/links. No credentials, application settings, model SDK clients or database objects are passed to the template.

Use `|md` for project/scope/title values or citation metadata in custom Markdown templates. Entry display text is already escaped. External records are never parsed as template source. Templates use an immutable Jinja sandbox, strict undefined variables, no exposed globals and no callable context objects. Inline templates are limited to 64KiB; rendered bodies are limited to two million characters. Local templates are operator-controlled; the sandbox alone is not a complete CPU/memory resource isolation boundary. See the [Jinja sandbox documentation](https://jinja.palletsprojects.com/en/stable/sandbox/).

A mandatory canonical evidence/status appendix is appended even if a custom presentation template omits its own citations. Custom document layouts therefore retain traceable record references and classification. A template must not be used to insert unsupported substantive claims as static prose.

Each revision stores title, trigger/event/run, template source/hash, definition, dependencies, input hash and a JSON manifest containing the exact rendered research view. Markdown and JSON are immutable, content-addressed Artifact records referenced by DocumentRevision. DocumentStore publishes fully written files atomically without overwriting an existing hash. Historical reads validate the file hash and project path.

## Selective regeneration

Before rendering, the service computes an input fingerprint from the document's selected sections, evidence/source/decision/review dependencies, scope/project identity and template. It ignores irrelevant records and incidental retrieval/update timestamps. A risk-only document does not regenerate just because an unrelated finding changed. New findings in domain B do not regenerate domain A unless a shared source, question, decision or other actual dependency changes.

Every wave is checked, but unchanged fingerprints create **no revision and no new output files**. Strategic documents are not considered on ordinary wave events unless that wave is an explicitly configured milestone. Template changes affect only document types using that template. A resolved decision affects related investigation/domain documents and milestone-eligible strategic documents; historical bytes and manifests remain unchanged.

This is dependency-based rendering, not semantic deduplication of prose. If a persisted record's substantive status/provenance changes, an affected document may receive a new revision even when much of its wording remains the same.

## Durable events and recovery

Research task completion queues its report event in the same transaction as the completed task and budget settlement. Domain maintenance is queued at the wave barrier. Decision review queues a milestone in the same transaction as the human resolution. The CLI drains review events immediately; programmatic review callers can drain them through DocumentationService or let the next workflow resume do so.

A rendering failure cannot roll back a completed investigation or erase external-call receipts. Each event's generation changes use a savepoint, so a failed event does not leave a partially committed document revision set. Failure status/attempt count and a sanitized audit error are retained. Replay uses the stable event key and dependency fingerprints. Project locks and uniqueness constraints prevent concurrent duplicate revisions.

```sh
uv run research-engine documents events PROJECT_UUID
# Fix the project template/policy or restore the artifact store, then:
uv run research-engine documents retry PROJECT_UUID EVENT_UUID
```

Normal workflow resume can retry a non-exhausted documentation event without repeating completed worker calls. After the retry limit, fix the cause and use the explicit retry command. If a final-run documentation event failed after the run reached a terminal research status, recover documents through these commands rather than starting another paid investigation. A process crash after writing a file but before SQL commit can leave an unreferenced artifact file; automatic garbage collection is not included.

## Inspect, export and milestones

```sh
uv run research-engine documents list PROJECT_UUID
uv run research-engine documents history PROJECT_UUID DOCUMENT_UUID
uv run research-engine documents show PROJECT_UUID DOCUMENT_UUID
uv run research-engine documents show PROJECT_UUID DOCUMENT_UUID --revision 1 --format json
uv run research-engine documents show PROJECT_UUID DOCUMENT_UUID --revision 1 --output artifacts/historical.md
uv run research-engine documents milestone PROJECT_UUID --name "Evidence gate reviewed" --reason "Human-defined checkpoint"
```

These commands never make paid calls. Whole-project JSON export includes the document register, revision manifests, domain membership and event history. Whole-project Markdown export includes a document register pointing to the generated artifact IDs. Generated documents are research records, not automatically approved strategic decisions.

## Verification

Automated synthetic tests cover the three automatic levels, no per-task Synthesis call, domain inheritance, shared scopes, selective updates, unchanged refresh, concurrent replay, human approval history, template-only changes, disabled types, retry bounds, original citation hashes, safe rendering, atomic storage and recovery without repeating a completed worker. Existing provider/budget/workflow tests remain unpaid. The additive migration is checked on a disposable database, including legacy backfill, downgrade/re-upgrade and preservation of the original task.

Observed verification: 113 tests passed with PostgreSQL enabled, with the paid test skipped; 75 database-free checks passed. Ruff, formatting, strict mypy, lockfile and migration drift checks passed. A synthetic CLI run produced seven configured documents and twelve revisions, retained historical bytes after a template change and created no revision on an unchanged refresh. No paid calls or actual business research were performed.

## Strategy and acceptance integration

New sections `objective_progress`, `research_gaps`, and `investigation_strategy` expose evidence coverage, remaining gaps and versioned plan rationale. `strategy_revised` and `plan_resolved` are configurable strategic milestones. A mandatory deliverable has separate evidence criteria and linked objective/decision gates; generating a file cannot satisfy those gates. Model-assisted milestone synthesis is opt-in via project `planning.strategic_synthesis_milestones`; its narrative remains an inference artifact with evidence IDs. Deterministic exports remain available without paid synthesis. See [planning and strategy](planning-and-strategy.md).
