# Implementation architecture

The supplied `08-adaptive-research-architecture.md` defines the architecture. Its domain research and agricultural pilot content are deliberately excluded under the implementation request. The repository was empty at intake; the specification was supplied before application implementation continued.

One process drives a LangGraph StateGraph and an async SQLAlchemy repository layer. PostgreSQL contains `research` application tables and independent `checkpoints` tables managed by LangGraph. No microservices, dashboard, vector index or background monitor are required. GPT Researcher is isolated in a subprocess per task, not a separate deployed service.

```mermaid
flowchart TD
  CLI --> Graph[LangGraph driver]
  Graph --> Scheduler[Deterministic scheduler and budget gates]
  Scheduler --> Worker[ResearchWorker interface]
  Worker --> GPTR[Isolated GPT Researcher subprocess]
  Worker --> Fixture[Synthetic worker]
  Graph --> Agents[Structured AgentProvider interface]
  Agents --> Direct[OpenAI / OpenRouter]
  Graph --> Originals[DNS-pinned original-source retrieval]
  Originals --> Evidence[Passage checks and semantic verification]
  Evidence --> Critic[Independent critical review]
  Critic --> Director[Follow-up planning and deduplication]
  Director --> Decisions[Versioned decision proposals]
  Decisions --> Human[Persisted human review and interrupt]
  Human --> Scheduler
  Graph --> SQL[(Application records)]
  Graph --> CP[(Graph checkpoints)]
  Graph --> Files[Immutable document / artifact stores]
```

## Boundaries

- `config.py`: typed settings, independent YAML sections, configuration hashes and provider capability declarations.
- `db/`: 28 project-scoped application models, explicit async sessions and versioned Alembic DDL.
- `providers/`: strict JSON Schema via the OpenAI SDK against independently selected OpenAI/OpenRouter endpoints. Bounded retries, timeouts and recorded explicit fallbacks.
- `workers/`: generic research request/result protocol, GPT Researcher subprocess adapter, deterministic synthetic fixtures.
- `agents/` and `prompts/`: validated structured outputs and external role instructions. Optional prompt directory overrides.
- `services/tasks.py`: project-serialized task DAG changes, duplicate merging, priorities, eligibility and state transitions.
- `services/budgets.py`: locked hierarchical reservations and idempotent settlement.
- `services/retrieval.py` and `documents.py`: public URL checks, DNS pinning, bounded download and content-addressed storage.
- `services/knowledge.py`: original passage validation, provenance and evidence relationships.
- `services/decisions.py` and `reviews.py`: append-only recommendations, explicit founder decisions and roadmap diffs.
- `workflow/engine.py`: adaptive waves, operation receipts, recovery, stopping and human checkpoints.
- `services/reporting.py`: evidence-linked Markdown/JSON exports without additional paid calls.
- `services/documentation.py` and `documentation_rendering.py`: durable generation events, task/domain/milestone identities, dependency hashes, safe templates and immutable citation-grounded document versions.
- `observability.py`: allowlisted structured metadata; no raw prompts, credentials or original documents in logs.

Graph state contains project/run/task IDs and control fields. External worker reports and context are saved as files and referenced by operation receipts, keeping large original documents out of PostgreSQL. Evidence passages, structured outputs and metadata remain in SQL for traceability. Object storage can replace DocumentStore without changing worker or provider protocols.

## Compatibility verification

The package index resolved GPT Researcher **0.17.0**, LangGraph **1.2.25**, checkpoint-postgres **3.2.1**, SQLAlchemy **2.0.58** and OpenAI **2.54.0**; all direct and transitive resolutions are in `uv.lock`. Installed source confirms constructor parameters `report_type`, `report_source`, `source_urls`, `query_domains`, `config_path`, and methods `conduct_research`, `write_report`, `get_research_sources`, `get_costs`, `get_step_costs`. A contract test checks these without creating paid requests.

Official references consulted: [GPT Researcher configuration](https://docs.gptr.dev/docs/gpt-researcher/gptr/config), [deep research](https://docs.gptr.dev/docs/gpt-researcher/gptr/deep_research), [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence), [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts), [OpenAI structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs), [OpenRouter structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs). Installed interfaces take precedence where online examples refer to a different release.

The three-level documentation design and the removal of automatic per-task Synthesis calls are described in [the documentation workflow](documentation-workflow.md). Strategic revisions are milestone-gated, extractive views over persisted records. Document generation does not make model or retrieval calls.

## Objective-led planning and strategic intelligence

The flow is now load → initial Director plan → optional approval → deterministic scheduling → concurrent worker/extractor/verifier/critic/analyst pipelines → wave Director plan → review/scheduling → completion assessment and milestone exports. Initial objectives no longer become worker questions unless the project explicitly configures the compatibility bypass. Plans and assessments live in SQL; bounded contexts and full planning-input artifacts retain traceability. Trusted project policies and prompt versions are bound to runs, while imported documents remain provisional data. See [planning and strategy](planning-and-strategy.md).

## Run timing

Scheduling and provider deadlines now use a persisted run-wide active-processing clock. The clock runs only while the driver executes, stops at approval and cooperative pause boundaries, and checkpoints in SQL every five seconds. Parallel work is counted once by elapsed run processing time. Wall elapsed time remains a diagnostic metric. See [active time accounting](active-processing-time.md).
