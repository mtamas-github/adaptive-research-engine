# Adaptive business investigation — architecture and implementation brief
*Revision 2 | 1 December 2026 | Hungary first*

Supersedes the orchestration approach in 06-research-specification.md and 07-setup-guide.md, not the underlying business documents or research protocol. Existing tasks.json is a seed backlog, not an exhaustive plan. This is an implementation specification, not executable software.

## Mission and constraints
Determine whether a founder-controlled Hungarian agricultural investment and management group is viable, identify alternative routes to market, and recommend the lowest-risk credible commercial pilot. Preserve the long-term ambition of agricultural management, crowdfunding and institutional funds; treat the order of development, entity structure, data SaaS, technology stack and funding mechanisms as hypotheses. Consider Romania, UK technology ownership and EU cross-border implications. Do not assume the business must proceed. Distinguish startup equity from agricultural project capital. Follow the source and safety protocol in document 06. No external outreach, financial transactions, regulatory applications or disclosure of private documents without approval.

## Architecture
Python, LangGraph StateGraph with durable checkpointing, PostgreSQL for project evidence and task state, immutable filesystem/object-store artifacts, Pydantic schemas, GPT Researcher as a replaceable research worker, direct model adapters for OpenAI/OpenRouter, search and retrieval adapters for official sources, optional LangSmith tracing with redaction. CLI first. Pin tested dependency versions and record model IDs, prompts and configuration hashes. Never store credentials in reports. Keep graph checkpoint state small; store evidence in the database and pass IDs. Use transactional idempotent writes, unique run IDs, bounded retries, concurrency caps and timeouts.

## Workflow
1. Ingest planning documents as hypotheses. Create decision register and initial coverage map; import existing 14 seed tasks.
2. Director creates a research wave from unresolved decisions, coverage gaps and dependencies; each task has an explicit evidence requirement and budget.
3. Scheduler checks prerequisites, deduplicates semantic equivalents, prioritises by decision impact, uncertainty, urgency and cost, reserves budget and fans out eligible tasks.
4. Research worker uses GPT Researcher for exploratory/deep web research, or targeted official document retrieval, data analysis and registry queries. Save original source snapshots where permitted, extracted text, report, context, usage and errors. Search Hungarian, English and Romanian as relevant.
5. Extract atomic claims into structured records. Verify each decisive claim against actual source passage, date, jurisdiction and scope. Reject unsupported citations; mark access failures. Financial calculations use deterministic code. Legal interpretation remains subject to professional review.
6. Independent critic challenges claims, seeks contrary evidence, identifies missing questions and proposes follow-up tasks. A different model may help but is not independent evidence.
7. Director merges new questions, resolves duplicates, records dependencies and schedules next wave. Contradictions trigger targeted investigations, not majority voting. Preserve evidence on both sides.
8. Strategist compares business alternatives and updates decision proposals, risks and affected commercial/technical roadmap milestones. Never silently overwrite founder-approved decisions. Material changes trigger a human checkpoint.
9. Stop when required decision gates are satisfied or explicitly unresolved, budget/depth/task limits are reached, or human input is needed. Resume from checkpoint after approval. Export executive decision memo, detailed reports, evidence register, task graph, open questions, risk register and roadmap change proposals.

## Minimum persisted schema
- Question: id, parent_ids, domain, text, jurisdiction, decision_ids, prerequisites, acceptance_criteria, priority, depth, status, budget, canonical_key.
- Run: id, question_id, model/provider, prompt_version, settings, start/end, usage, estimated/actual cost, artifact paths, error, status.
- Source: id, URL, publisher, publication/effective/retrieval dates, source type, access/license constraints, snapshot hash.
- Evidence: id, source_id, exact locator/page/article, excerpt, extraction method, verification status.
- Claim: id, text, jurisdiction, time period, units/currency, evidence_ids, opposing_evidence_ids, status (supported/conditional/disputed/unsupported), confidence rationale.
- Hypothesis and Risk: id, statement, impact, evidence_ids, unresolved tests, mitigation and owner.
- Decision: id, alternatives, criteria, prerequisite question_ids, supporting/opposing claim_ids, recommendation, approval status, version, affected milestones.
- TaskEdge and AuditEvent: dependency/discovery/reopening relation, timestamps, origin, actor and reason.

## Initial coverage domains
Market and financing demand; competition and accounts; regulatory permissions; corporate/tax structure; agricultural economics; fraud/default/collateral; data availability/licensing; agricultural public funding; AI/startup grants; unit economics; customer behaviour; acquisition channels; operations; legal enforceability; technology/security; alternative strategies; historical failures; international expansion. Every domain may generate new domains and cross-domain investigations. Do not mark a domain complete merely because a report exists.

## Decision gates
D1: Real unmet financing need versus grants and subsidised bank credit. D2: Affordable compliant route (including regulated partner and conflicts). D3: Credible project selection and fraud controls. D4: Viable farmer/investor acquisition and project-level economics. D5: Data access and measurable value of intelligence. D6: Pilot operating model, staffing and capital requirements. D7: Fundraising timing and founder control. D8: Go, conditional go, pivot or stop. Require source-backed evidence and explicit human validation; interviews, partner quotes, real project records and legal opinions are not replaceable by web research.

## Model routing and budget
Configure provider/model per role: inexpensive structured extraction/classification, capable planning and synthesis, separate critical review. Benchmark both OpenAI and OpenRouter on identical representative questions, validate structured output/tool support, compare citation accuracy and costs. Keep API secrets local; consider provider routing/privacy before sending confidential data. Initial example pilot budget $25–50, max 20 tasks, max 3 discovery waves, 2 concurrent workers; adjustable, not cost estimates. Reserve estimated worst-case task budget before dispatch, track search and model usage, stop at conservative threshold, set provider-side caps where available. GPT Researcher post-run cost alone cannot enforce a hard cap; disclose overshoot risk and limit in-flight calls/tokens.

## Implementation acceptance criteria
- Import seeds and existing reports without treating them as verified facts.
- A fixture discovery produces a novel follow-up task, another merges as duplicate, a dependent task waits, and a contradiction generates targeted research.
- Critic rejects an unsupported claim even when report cites a real but irrelevant URL.
- Source failures become explicit blocked tasks, not fabricated evidence.
- Run interrupted mid-wave resumes without duplicating committed findings or repeating completed work unnecessarily.
- Budget exhaustion prevents new dispatch; retries and depth are bounded.
- Material recommendation change pauses for human approval and records proposed roadmap diff.
- End-to-end pilot demonstrates two or more adaptive waves and produces decision memo with traceable evidence and unresolved blockers.

## Implementation order
1. Schemas, persistence, task queue, run artifacts and fixtures. 2. Provider and GPT Researcher adapters; benchmark and pin. 3. LangGraph orchestration, checkpoints and budget gates. 4. Evidence extraction/verification and critic. 5. Director replanning and decision proposals. 6. End-to-end pilot on agricultural grant co-financing and crowdfunding conflicts. 7. Expand across domains only after acceptance tests. Dashboard, vector search and unattended monitoring can wait. Existing starter remains useful for isolated worker experiments but is not the full investigation engine.

## References
- GPT Researcher: https://docs.gptr.dev/docs/gpt-researcher/gptr/deep_research
- Configuration: https://docs.gptr.dev/docs/gpt-researcher/gptr/config
- LangGraph: https://docs.langchain.com/oss/python/langgraph/graph-api
- Human checkpoints: https://docs.langchain.com/oss/python/langgraph/interrupts
