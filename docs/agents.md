# Agent configuration

Research roles use separate structured calls. Default documentation is extractive; project configuration may enable paid milestone synthesis. They can share a model profile or use independent OpenAI/OpenRouter profiles. A different model does not constitute independent evidence.

| Role | Responsibility | Output |
|---|---|---|
| director | Initial strategy, domains, wave adaptation and evidence coverage assessments | StrategicPlan |
| researcher | Execute a task via ResearchWorker / GPT Researcher | WorkerResult |
| extractor | Atomic claims, source passages and knowledge gaps | Extraction |
| verifier | Original passage, stance, scope, time and jurisdiction assessment | Verification |
| critic | Challenge findings and propose targeted investigations | Critique |
| analyst | Evidence-linked decision and roadmap proposals | DecisionAnalysis |
| synthesis | Configurable provider role retained for explicitly invoked synthesis; no automatic per-task call | Synthesis |

Role templates live in `src/research_engine/prompts/ROLE.txt`. Prefer project `agent_instructions` extensions for customization. `ARE_PROMPT_DIR` can replace all used role templates, including `researcher.txt` and `verifier_secondary.txt` when enabled. The adapter explicitly binds the project's controlled research brief into GPT Researcher; effective worker briefs and prompt hashes are recorded before dispatch. Researcher uses the explicit FAST/SMART/STRATEGIC profiles; other roles use independent assignments.

All structured outputs use extra-field-forbidding Pydantic schemas. Strict JSON Schema is sent to providers; every response is validated again locally. Refusal, truncation and malformed output trigger bounded recovery or failure. Agents cannot change SQL budgets, task state transitions, deterministic eligibility, the DAG, human resolutions or approved decisions.

Retrieved text is framed as untrusted data in system/user prompts; embedded instructions must be ignored. Agents have no shell, filesystem execution or outbound messaging tools. Verification additionally requires an exact passage match against independently retrieved originals. This layered approach reduces prompt injection risk; it does not prove a model is immune. Run GPT Researcher's scraper in a network-restricted environment for adversarial sources.

The optional `embeddings` assignment selects a separate embedding profile. Context filtering is selected independently. The configured keyword filter remains active even with an embedding assignment; upstream default model names are not silently selected.

Current Economy/Balanced/Deep assignments, reasoning settings, pricing and premium approval behavior are documented in [model profiles](model-profiles.md).

Reports, living domain documents and strategic milestone documents use [the documentation renderer](documentation-workflow.md). This replaces the previous per-task Synthesis call and prevents documentation maintenance from silently adding model expenditure.

## Project instruction binding

Run provenance freezes all effective prompt texts/hashes plus validated project configuration. Trusted `agent_instructions` extensions join the role system prompt; external documents remain untrusted data. The Director returns `StrategicPlan` before workers and after waves, rather than a task-local follow-up plan. The GPT Researcher adapter explicitly passes a controlled methodology brief through its supported `agent` and `role` parameters, including nested deep researchers. The configured Synthesis agent is invoked only for explicitly enabled initial/run-completion milestones.
