# Configuration reference

The [evidence-first acquisition guide](evidence-first-acquisition.md) documents
`config/acquisition.yaml`, project scope/permission overrides, per-operation model
profiles, coverage limits and frozen-run compatibility. Its validated schema is
[`schemas/acquisition.schema.json`](schemas/acquisition.schema.json).

Application settings use Pydantic Settings, environment prefix `ARE_`, and optional `.env`. The CLI loads `.env` before resolving model variable substitutions. Secrets must be provided through environment variables; YAML stores only environment variable names.

| Setting | Default | Purpose |
|---|---|---|
| `ARE_DATABASE_URL` | local asyncpg PostgreSQL URL | Application records |
| `ARE_CHECKPOINT_URL` | local psycopg URL with checkpoints search path | Durable LangGraph state |
| `ARE_CONFIG_DIR` | `config` | Independent configuration files |
| `ARE_EXECUTION_PROFILE` | execution.yaml default (balanced) | Economy/Balanced/Deep selection |
| `ARE_STORAGE_DIR` | `data/documents` | Original immutable snapshots |
| `ARE_ARTIFACT_DIR` | `artifacts` | Reports and external-result receipts |
| `ARE_PROMPT_DIR` | packaged prompts | Optional `ROLE.txt` overrides |
| `ARE_LANGSMITH_TRACING` | false | Opt-in graph tracing |
| `ARE_ALLOW_SENSITIVE_TRACING` | false | Required explicit consent for tracing |

Unknown YAML fields fail validation. Configuration snapshots and hashes are stored on each run. Resume uses the stored settings; editing YAML affects new runs. Secrets are read from the current environment and are never copied into snapshots. Prompt hashes are recorded per execution.

## Independent YAML files

- `models.yaml`: named ModelProfile objects. Required: provider (`openai` or `openrouter`), model ID and `api_key_env`. Optional: purpose (`chat`/`embedding`), temperature, output token limit, input character limit, reasoning effort, timeout, retries, concurrency, explicit fallback profile names, structured/tool capability flags and estimated input/output prices per million tokens. The active model IDs and prices are explicitly configured from the requested, verified catalogue; SDK defaults are not used.
- `agents.yaml`: role-to-profile assignments. Every live role must be assigned. `embeddings` is optional and must use an embedding profile.
- `research.yaml`: standard/deep mode, web/local/hybrid sources, recursive depth/breadth, whole-worker timeout, allowed domains, explicit source URLs, document paths, download limit and preservation permission. GPT Researcher requires explicit network opt-in. Local project documents can also be attached through a project manifest.
- `search.yaml`: GPT Researcher retriever name (or comma-separated names), secret variable name and original-source retrieval retry count. Unsupported names fail instead of silently using Tavily.
- `limits.yaml`: project/run allocation, per-task lifetime ceiling, maximum attempted tasks, discovery depth, follow-ups per task, research waves, duration, concurrency and task retries. A task's own estimated allocation is reserved for each attempt. Retrying consumes its lifetime ceiling; configure headroom deliberately.
- `workflow.yaml`: human review policy, critical blocker policy, priority/information/cost weights and duplicate similarity threshold.
- Project manifest: name, description, objectives, seed tasks, hypotheses, proposed decisions and local documents. See `examples/project.yaml`. Imported documents are explicitly unverified; imports do not create findings.

## Pricing and capability checks

Paid structured calls require nonzero estimated input/output prices. Before each call, the engine checks that the remaining task allocation can cover a conservative character/token/output/retry/fallback bound. GPT Researcher's autonomous internal search/model spend is only available after execution; reserve a conservative whole-task allocation and configure provider-side caps.

Capabilities are declarations, not a universal model catalogue. Unsupported temperature/reasoning combinations fail local validation. OpenRouter requests strict JSON Schema, `require_parameters=true` and disables its implicit provider fallback. Direct OpenAI requests strict JSON Schema. Unsupported remote model capabilities fail explicitly and may use only configured fallbacks, with audit events. `models check --connect` explicitly invokes paid structured probes. The current agents do not require tools; `tools` records a model's declared capability for replacement adapters.

Model prices, IDs, reasoning support and tool support change; select and validate your own models. Example profiles intentionally contain no model identifiers or invented price estimates.

## Configured live profiles

See [model profiles](model-profiles.md) for the verified catalogue, standard USD prices, agent routing, compatibility findings and exact staged smoke commands. `config/execution.yaml` chooses Balanced; `execution-profiles/economy.yaml`, `balanced.yaml` and `deep.yaml` provide independent overrides. CLI `--profile` overrides the environment/default selection for new runs. Resume uses the saved profile snapshot.

Model profiles also validate `supported_reasoning_efforts`, `token_limit_parameter` and `requires_approval`. Premium profiles cannot be automatic fallbacks. `run start` / `run resume --approve-model PROFILE` explicitly authorizes an already assigned premium model for that invocation and records the approval; the flag itself does not change routing. Deep's `verification_passes: 2` uses `verifier_secondary` after original-passage matching.

Research settings now include independent fast/smart/strategic/embedding profile references, source curation, explicit context filtering, worker-wide reasoning effort, iteration and search-result bounds. A configured embedding no longer overrides keyword filtering. GPT Researcher's three chat assignments must share the isolated endpoint and credential slot; embeddings use their own explicit client credentials.

## Project documentation configuration

`config/documentation.yaml` provides document definitions, templates, event policies and milestone gates. A project manifest can override these under `documentation`; `documents configure` applies a YAML override to an existing project. Task seed objects may specify domain names, and generated follow-ups inherit them. See [the complete reference and examples](documentation-workflow.md). Changes to document templates/types do not require code or paid model calls.

## Project research configuration

Project manifests now include trusted methodology, evidence policy, initial/wave planning and approval policies, agent instruction extensions, research depth/breadth, typed objectives/decisions, and required deliverable criteria. Settings and effective prompts are frozen per run. See [planning configuration and defaults](planning-and-strategy.md) and [the JSON Schema](schemas/project.schema.json).

## Strategic planning execution envelope

Balanced resolves the Director to `sol_strategic` with a 900-second single-attempt timeout, 32,768 output tokens and 100,000 context characters. `workflow.strategic_context_chars` is an optional technical override for planning-context packing; absent it, the project's `planning.context_chars` applies. Exact requests and safe attempt diagnostics are persisted before/after dispatch. Neither profile edits nor this override change stored project objectives, methodology or evidence/deliverable requirements. See [timeout diagnosis](incidents/2026-12-01-initial-planning-timeout.md).

## Active processing limit

`limits.max_seconds` counts cumulative active processing, excluding approval waiting, cooperative idle pauses and time between driver invocations. No YAML changes are required. Balanced retains 1,800 active seconds; model timeouts and spending controls remain independent. See [active time and recovery](active-processing-time.md).
