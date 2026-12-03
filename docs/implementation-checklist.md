# Implementation checklist

Architecture read: `08-adaptive-research-architecture.md` (Revision 2, supplied during setup). Domain-specific seeds, research and pilot execution are intentionally excluded by the technical-only request. Detailed limitations are in `limitations.md`.

- [x] Environment inspection, Python 3.12, uv, resolved dependencies and lockfile
- [x] PostgreSQL Compose startup, async SQLAlchemy, reviewed migration and project-scoped records
- [x] Independent validated configuration, model profiles and OpenAI/OpenRouter adapters
- [x] Replaceable ResearchWorker and isolated GPT Researcher adapter; installed interface contract checked
- [x] Research, evidence, decision, review, audit, artifact and hierarchical budget models
- [x] PostgreSQL LangGraph checkpoints and bounded adaptive orchestration
- [x] External prompts and validated structured agents with bounded recovery
- [x] Dynamic task creation, text deduplication, prioritisation, DAG checks and dependencies
- [x] Original-source retrieval, passage verification, critical review and targeted contradictions
- [x] Transactional budget reservations, idempotent settlements and execution constraints
- [x] Human review, pause/resume, committed operation reuse and uncertain-call blocking
- [x] CLI, project manifest/document import and traceable Markdown/JSON exports
- [x] Deterministic unit/adapter tests and real PostgreSQL end-to-end tests
- [x] README, development/configuration/schema/workflow/agent/CLI/testing/troubleshooting guides and ADRs
- [ ] Optional paid provider/GPT Researcher smoke tests and model benchmarks (not authorized or executed)

Verified: 131 passed, 1 optional paid test skipped; 53 PostgreSQL integration tests and 78 unit/adapter/configuration/rendering checks. Ruff, formatting, strict mypy, fresh migration upgrade/downgrade/re-upgrade, drift checks, doctor and a real synthetic CLI walkthrough passed. The PostgreSQL integration suite uses synthetic content and mocked model calls; no real business research is included.

## Live model configuration follow-up

- [x] All requested model IDs and standard prices verified with unpaid provider catalogue/documentation GET requests
- [x] Economy/Balanced/Deep profiles, exact Balanced assignments and explicit premium approval guard
- [x] Separate GPT Researcher FAST/SMART/STRATEGIC profiles, embedding configuration, keyword filtering and source curation
- [x] LangChain-compatible GPT-6.2 reasoning overrides and callback token/cost receipts
- [x] Reasoning tokens counted once, provider-reported costs preserved separately, mixed-cost database settlement tested
- [x] OpenAI/OpenRouter endpoint and worker embedding credential isolation
- [x] OpenAI, OpenRouter and Tavily secret presence checked without exposing values
- [x] Stage-scoped $5/$10 paid smoke commands prepared with explicit opt-in and unpaid planning
- [x] Full unpaid test suite, catalogue checks, Ruff, mypy, doctor and migration drift checks passed
- [ ] Paid inference/retrieval smoke execution remains unauthorized and was not run

## Documentation workflow follow-up

- [x] Reviewed raw artifacts/manual exports and identified missing domain, revision and selective-update capabilities
- [x] Investigation reports, wave-maintained domain documents and strategic milestone documents
- [x] Task/domain membership, shared duplicate scope, inherited follow-up scope and legacy migration backfill
- [x] Immutable Markdown/JSON revisions with citation snapshots, template source/hash and dependency fingerprints
- [x] Verified facts, inferences, assumptions, recommendations, contradictions and explicit human approvals kept distinct
- [x] Per-project document types, sections, selectors, templates and generation policies
- [x] Transactional outbox, bounded render recovery and no replay of completed research calls
- [x] Removed automatic per-task paid Synthesis; deterministic rendering makes no model/search calls
- [x] CLI maintenance/history/export, generic examples and configuration documentation
- [x] 131 unpaid tests passed; Ruff, formatting, mypy, lockfile, migration and synthetic CLI walkthrough passed

## Objective-led planning and strategic intelligence

- [x] Versioned initial/wave plans, discovered domains and deterministic backlog/DAG changes
- [x] Initial-plan and material-objective/approved-decision human approval gates
- [x] Bounded relevance-ranked historical context, critical blockers and full input manifests
- [x] Trusted project methodology and prompt snapshots, actual nested-worker instruction binding
- [x] Provisional background provenance, independent evidence criteria and contradiction reopening
- [x] Task/question/objective/decision/deliverable assessments and decision-readiness reviews
- [x] Distinct run termination and investigation-completion assessments
- [x] Versioned documentation integration and optional milestone-only paid synthesis
- [x] Schema/example/CLI/architecture/limitations documentation and disposable migration checks
