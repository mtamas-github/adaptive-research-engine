# Objective-led investigations and strategic planning

The engine now plans before starting workers and reassesses the accumulated investigation after each wave. Nothing in this workflow supplies a business-domain backlog. Background narratives, prior reports and generated content remain provisional.

## Project specification

The complete machine-readable schema is [project.schema.json](schemas/project.schema.json). Regenerate it with `uv run research-engine project schema --output docs/schemas/project.schema.json`. The authoritative Pydantic types are `ProjectSpec` in `services/importing.py` and `ProjectResearchConfig` in `project_config.py`. Unknown fields are rejected.

| Manifest option | Meaning and default |
| --- | --- |
| `name`, `description` | Required project name and planning background |
| `objectives` | Strings for compatibility, or `{key, text, acceptance_criteria}` records; criteria carry `key`, `text`, `min_independent_sources` (default 2) |
| `domains`, `tasks` | Optional seed domains and questions; tasks may be strings or `{text, domains}`; leave tasks empty for objective-led planning |
| `hypotheses`, `assumptions`, `strategic_preferences` | Separate provisional knowledge records; founder preferences are not factual evidence |
| `documents` | Paths or `{path, classification, origin, description}`; relative to the manifest, copied to immutable storage with hashes |
| `methodology` | Trusted `instructions`, `scope`, `source_preferences`, `critical_constraints`, `alternative_explanations` |
| `evidence_policy` | Original sources and independent validation are mandatory; `min_independent_sources: 2`, `investigate_disconfirmation: true`; imported status cannot be changed to verified |
| `planning` | Initial planning, wave planning, approval, budget and bounded context controls below |
| `research_depth`, `research_breadth` | Optional per-project GPT Researcher depth/breadth overrides; these differ from the scheduler's task depth |
| `agent_instructions` | Trusted instruction extensions keyed by agent role, including `verifier_secondary` where used |
| `human_review_gates` | Objective changes and approved-decision reconsideration always require approval; optional `completion` gate |
| `decisions` | Typed strategic decisions described below |
| `required_deliverables` | Typed research-coverage gates described below |
| `documentation` | Existing configurable document types, sections, inline templates and generation policies |

Document classifications are `reported_unverified`, `preliminary`, `inference`, `hypothesis`, `assumption`, `estimate`, `strategic_preference`, or `open_question`. All remain unverified on import. Matching a background quote verifies attribution only and cannot independently validate its empirical content. The extractor also distinguishes these classifications from direct empirical claims. Verified factual claims, contradictions and approved decisions are separate persisted evidence/review states.

`planning` defaults:

```yaml
planning:
  enabled: true
  objectives_as_tasks: false
  approve_initial_plan: false
  wave_planning: true
  operation_budget: 2
  context_chars: 30000
  max_plan_tasks: 20
  max_domains: 50
  strategic_synthesis_milestones: []
```

`operation_budget` reserves each initial/wave Director operation and optional strategic synthesis separately against project and run budgets, capped by the profile's task allocation. Receipts preserve actual provider costs, estimates and billed reasoning tokens through the existing accounting. Default exports have no inference cost. Budget stages do not advance automatically. Disabling planning requires the explicit compatibility setting `objectives_as_tasks: true`; this is the only automatic objective-to-worker bypass. A supplied task list normally still receives initial strategic review.

Decisions accept `key`, full `text`, `alternatives`, `evaluation_criteria`, `required_evidence`, `acceptance_criteria`, `dependencies` (other decision keys), `unresolved_questions`, and `requires_human_approval` (default true). Evidence requirements use the same typed criteria as objectives. Analyzer proposals inherit seed evidence gates; model proposals never approve decisions. Decision readiness and human approval remain distinct. A Director assessment may explicitly resolve listed open questions using evidence-backed coverage; the original questions and resolution history remain recorded.

Required deliverables accept `key`, `text`, `document_type`, `mandatory`, `objective_keys`, `decision_keys`, and `acceptance_criteria`. A document must exist, its linked objectives and decisions must have coverage, and its own criteria must pass. Document generation alone cannot satisfy a deliverable. Mandatory deliverables block a satisfied-investigation outcome. Custom document types must be configured in `documentation.document_types`.

## Planning and application

An initial Director input includes project description/objectives, methodology, background excerpts and provenance, assumptions, hypotheses, preferences, seed domains, complete strategic decisions, acceptance criteria, deliverables, budgets and execution limits. It returns a `StrategicPlan` with strategy/rationale, domain proposals, prioritized questions, dependencies, evidence requirements, expected decision contributions, task changes, coverage assessments, challenged claims and approved decisions requiring reconsideration.

Plans are versioned per project and uniquely keyed per run/stage. The initial plan can require human approval before any task is created or worker dispatched. New objective proposals and approved-decision reconsideration always gate the entire proposed plan. Automatic changes apply atomically after project-scoped reference, DAG, task-state, domain and limit validation. Invalid proposals are retained as rejected plans and require human attention. Rejecting an approval cancels the run; modified plans require a new validated proposal rather than arbitrary unvalidated text.

Wave planning runs after the worker barrier and evaluates accumulated knowledge across domains. Extraction, original-source verification, independent passes, critical review and decision analysis remain per task. The Director can reprioritize pending work, defer/cancel obsolete work, identify duplicate investigations, replace dependencies, assign existing questions to domains, or reopen addressed questions. Task revisions retain before/after records and dependency snapshots; plan records retain the change rationale. Reopened tasks receive a new investigation epoch so old operation receipts are not reused as new research. Historical evidence is retained.

## Historical context

Structured retrieval is always project-scoped. Lexical ranking uses the objective/backlog or current question across findings, evidence, assumptions, contradictions, risks, opportunities, full decisions/alternatives, open questions, objective assessments, dependencies and previous plans. There is no latest-50 cutoff and no paid embedding index. Unresolved contradictions/risks, critical records and approved decisions receive mandatory priority regardless of age. Critical constraints are part of the trusted configuration.

Full retrieved planning input is content-addressed before prompt packing, and each plan records its artifact hash/location, the packed projection and prompt hash. Text is progressively abridged; ranked collections are then reduced if needed, with an explicit compression notice and full-input reference. Original database rows and evidence remain authoritative. Agents without relevant original evidence must report insufficient coverage. Extremely large mandatory sets can overflow an individual prompt; their full manifest remains available for operator inspection rather than claiming that every record fits. This local lexical retrieval currently reads project records before ranking; it is intended for bounded projects, not an enterprise search index.

Run provenance freezes the resolved project research configuration and every effective prompt/version/hash. Resumes use these snapshots even if project settings or local prompt files change. Trusted instruction extensions are placed in system instructions, not extracted from background documents. Director and analyst context includes the complete relevant decision question and gates, rather than just a recommendation.

## Actual worker instructions

The installed GPT Researcher 0.17.0 constructor supports `agent` and `role`. Both are supplied with a controlled brief containing the assigned question, scope, methodology, criteria, evidence requirements, source preferences, disconfirmation requirements and expected contribution. The effective brief and prompt hash are persisted on the task before dispatch. `researcher.txt` is no longer the presumed integration point: project researcher extensions are explicitly passed in the brief.

The installed deep-research implementation creates nested researchers without inheriting role/configuration callbacks. The private subprocess binds its exported researcher factory to carry the same role, source constraints, configuration and accounting callback into nested researchers. Deep search-query planning also receives the controlled scope. This patch is process-local, version-tested, and does not modify the installed library or provider endpoint isolation. It is not an adversarial security sandbox.

## Completion and stopping

Coverage assessments distinguish `uninvestigated`, `partially_investigated`, `evidence_insufficient`, `contradictory_evidence`, `addressed`, `requires_human_investigation`, and `blocked`. Task execution status remains separate: a worker can finish while its research coverage remains insufficient. Omitted criterion assessments remain explicit gaps.

A criterion needs a positive coverage assessment, persisted verified direct supporting evidence, the configured number of distinct original source contents and publisher/host groups, and disconfirmation investigation when required. Repeated URLs/identical copies and imported backgrounds do not provide independent corroboration. All specified criteria must pass. Opposing verified evidence and challenged claims prevent unqualified addressed status. Source ownership/real-world independence still needs semantic/human judgment; distinct content hashes alone do not establish editorial independence.

Exact matching claims receiving new opposing original evidence challenge earlier findings automatically; the Director can link other semantic contradictions using `challenged_claim_ids`. The old evidence and approvals remain intact, objectives/questions reopen, and affected decisions are flagged for reconsideration. Objective assessment history records reopening rationale.

Run termination reasons distinguish satisfied objectives, budget exhaustion, execution limits, human review, critical blockers, no eligible tasks, insufficient available evidence, cancellation and planning failure. `runs.status: completed` means the driver stopped normally. `run completion RUN_ID` exposes the separate `investigation_status: satisfied|incomplete`, remaining objective/deliverable/decision/question gaps and whether further automated/human investigation is justified. Unresolved material coverage is never reported as a satisfied investigation.

## Documents and optional synthesis

Individual investigation reports, domain living documents (including newly discovered domains), and milestone strategic documents retain immutable revisions and citation closure. The added sections `objective_progress`, `research_gaps`, and `investigation_strategy` expose assessments, criteria and strategy history. `strategy_revised` and `plan_resolved` are configurable strategic milestones; exports remain deterministic and only changed input fingerprints produce revisions.

Optional `planning.strategic_synthesis_milestones: [initial, run_completed]` enables separately budgeted model-assisted narrative at those boundaries, using the configured synthesis agent. It is off by default. Narrative artifacts remain labelled inferences with evidence IDs, and appear in strategic document inferences alongside deterministic exports. Initial synthesis runs only when the initial plan is applied immediately. A plan held for human approval retains deterministic exports and defers any narrative until a configured later milestone. No automatic premium escalation is enabled.

## Preparing and starting a real project

Start from [strategic-project.yaml](../examples/strategic-project.yaml), replace the example business scope, acceptance criteria and background file, and use a new project name. Set `approve_initial_plan: true` for the first comprehensive investigation. Keep the standard profile limits until a separate budget change is deliberately authorized.

Unpaid preparation:

```sh
uv run research-engine db migrate
uv run research-engine project validate examples/strategic-project.yaml
uv run research-engine project schema --output /tmp/project.schema.json
uv run research-engine doctor --profile balanced
uv run research-engine project create --spec examples/strategic-project.yaml
```

Import prints the project UUID and performs no research. An optional `run start PROJECT_ID --profile economy --synthetic` uses deterministic fixtures only; use a disposable example project because it persists synthetic evidence.

The following starts paid research and is provided for later use only. GPT Researcher's existing network opt-in must first be enabled in the chosen configuration directory (`research.allow_unrestricted_worker_network: true`); restrict upstream egress externally as appropriate. Set `research.source: hybrid` if workers should search imported files as well as the web; initial planning reads imported background excerpts regardless of worker retrieval mode. Ensure OpenAI, OpenRouter and Tavily keys are available in `.env`, choose a funded profile, and review its project/run/task limits. Planning itself uses paid inference.

```sh
uv run research-engine run start PROJECT_ID --profile balanced
uv run research-engine plan list PROJECT_ID
uv run research-engine plan show PROJECT_ID PLAN_ID
uv run research-engine review list PROJECT_ID
uv run research-engine review resolve REVIEW_ID approved --note 'Approved the initial investigation plan'
uv run research-engine run resume RUN_ID
uv run research-engine assessment list PROJECT_ID
uv run research-engine run completion RUN_ID
uv run research-engine documents list PROJECT_ID
```

Review CLI option names are listed by `review resolve --help`. Continue through human reviews; an approved research plan does not approve strategic business decisions. Inspect the completion assessment before increasing a budget or authorizing a subsequent investigation.
