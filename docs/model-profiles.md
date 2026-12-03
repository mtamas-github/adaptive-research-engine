# Live model profiles and staged smoke tests

Verified on **1 December 2026** using unpaid catalogue/documentation GET requests. No inference, embeddings, Tavily search, agricultural research or paid quality benchmark was executed. The existing `.env` was not rewritten. OpenAI, OpenRouter and Tavily credentials are present; no credential values are included in configuration, logs or snapshots.

## Availability and standard pricing

All eight distinct requested models (seven chat models and one embedding model) are available in the checked catalogues. There are nine configured profiles because Terra has medium/high reasoning variants. The supplied chat prices match the current catalogues/documentation. Rates below are USD per million tokens at standard inference rates; estimates do not assume cached-input, Batch or Flex discounts.

| Provider | Model | Input | Output |
|---|---|---:|---:|
| OpenAI | gpt-6-luna | 0.10 | 0.50 |
| OpenAI | gpt-6.1-terra | 1.00 | 5.00 |
| OpenAI | gpt-6.2-sol | 2.00 | 10.00 |
| OpenAI | gpt-6.2-astra | 8.00 | 40.00 |
| OpenRouter | google/gemini-4-hydrogen | 1.50 | 7.50 |
| OpenRouter | google/gemini-4-carbon | 4.00 | 20.00 |
| OpenRouter | anthropic/claude-opus-5.5 | 4.00 | 20.00 |
| OpenAI | text-embedding-3-small | 0.02 | n/a |

Verification evidence is saved in [verified-models.json](catalogues/verified-models.json), with source links and timestamp. The initial API catalogue snapshot is [provider-models.json](catalogues/provider-models.json). OpenAI's authenticated `/v1/models` establishes account-visible availability, while individual model documentation establishes prices, API families and supported features. OpenRouter's `/api/v1/models` exposes pricing, reasoning efforts and parameter support directly. Catalogue presence does not prove a successful inference request or guarantee account quota.

Official sources: [Luna](https://developers.openai.com/api/docs/models/gpt-6-luna), [Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra), [Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol), [Astra](https://developers.openai.com/api/docs/models/gpt-6.2-astra), [embeddings](https://developers.openai.com/api/docs/models/text-embedding-3-small), [OpenRouter catalogue](https://openrouter.ai/api/v1/models), [OpenRouter usage accounting](https://openrouter.ai/docs/cookbook/administration/usage-accounting), [OpenAI reasoning billing](https://developers.openai.com/api/docs/guides/reasoning).

## Agent assignments

The default selection is `balanced` in `config/execution.yaml`. Profiles merge explicit overrides into the base model/agent/research/policy settings; they do not silently choose a substitute when a model is unavailable.

| Role | Economy | Balanced (default) | Deep |
|---|---|---|---|
| Director | Terra / medium | Sol / high | Sol / high |
| Extractor | Luna / low | Luna / low | Terra / medium |
| Verifier | Luna / low | Terra / medium | Sol / high |
| Additional verifier | none | none | Opus 5.5 / high |
| Critical reviewer | Hydrogen / low | Opus 5.5 / high | Opus 5.5 / high |
| Decision analyst | Terra / medium | Sol / high | Sol / high |
| Synthesis | Hydrogen / low | Carbon / high | Carbon / high |

Deep requires both verification assessments to accept the original passage. Exact original-passage matching remains mandatory before either model assessment; model agreement is not independent evidence.

Economy reduces output limits, search breadth, research iterations and concurrency. Balanced permits two concurrent tasks, a $25 run allocation and $10 lifetime task ceiling. Deep uses recursive depth/breadth 3, a second verification assessment, one concurrent task and a $25 allocation. These are configurable scheduling ceilings, not expenditure authorization or guaranteed billing caps. Smoke commands derive smaller one-task policies and disable follow-up creation.

Switch profiles with `--profile economy|balanced|deep`, `ARE_EXECUTION_PROFILE`, or the default-profile YAML. Run settings are snapshotted; resume uses the original snapshot. Secrets are read from the current environment. Edit YAML to change assignments/prices without changing Python.

Astra is defined as `astra_high`, unassigned in all profiles, with `requires_approval: true`. It cannot be an automatic fallback. Premium use requires deliberately assigning it to a structured role and passing `--approve-model astra_high` on that run invocation. The approval is recorded in AuditEvent and does not change assignments or enable automatic escalation. Resume needs a new invocation-level approval for any further premium calls. GPT Researcher and the smoke commands exclude premium models entirely.

## GPT Researcher settings and compatibility

All three execution profiles retain the requested model identities:

```text
FAST_LLM=openai:gpt-6-luna
SMART_LLM=openai:gpt-6.2-sol
STRATEGIC_LLM=openai:gpt-6.2-sol
EMBEDDING=openai:text-embedding-3-small
CURATE_SOURCES=True
CONTEXT_FILTER=keyword
```

An embedding assignment no longer silently switches context filtering to embeddings. With keyword filtering, embedding configuration can remain idle; configuring the model does not itself incur embedding charges.

Verified installed versions: GPT Researcher 0.17.0, LangChain 1.5.2, langchain-core 1.8.5, langchain-openai 1.8.5, OpenAI SDK 2.54.0. No dependency upgrades were necessary; `uv.lock` remains the tested resolution.

Compatibility issues and handling:

- GPT Researcher 0.17.0 has stale GPT-6.2 reasoning/temperature allowlists. The adapter uses documented `LLM_KWARGS` to set an explicit worker-wide reasoning effort and `temperature=None`, avoiding silent omission of reasoning or an unsupported sampling value. Balanced/Deep use high; Economy uses low. Agent reasoning assignments remain independent of these worker-wide settings.
- Its built-in pricing table also lacks current GPT-6.2 prices and assumes outdated cache discounts. `get_costs()` and step costs are retained only as **upstream estimates**. A LangChain callback records actual token metadata and recalculates conservative estimates using our verified standard rates, including reasoning tokens.
- OpenRouter Gemini entries advertise `max_tokens`, so the router adapter sends that field. OpenAI uses `max_completion_tokens`. Router requests strict schema support, required parameters and no implicit provider fallback. API endpoints and credentials are explicit and isolated, including the worker's separate embedding credential slot.
- The structured-agent Chat Completions path sends no tool calls. OpenAI Luna tool calling on that API requires reasoning `none`, while Terra requires Responses for tools. The chosen reasoning-enabled structured-output calls do not request tools. Supporting a future tool agent requires validating that API family separately.
- Upstream GPT Researcher retries can include a fixed ten-attempt wrapper in addition to SDK behavior. The adapter bounds subprocess duration and disables SDK retries in smoke profiles, but cannot impose a hard upstream billing cap. Use provider-side caps before authorizing a stage.
- GPT Researcher's network scraper is not an egress sandbox. Balanced explicitly enables hybrid worker retrieval and network access; Economy and Deep retain network opt-in false. An explicitly authorized retrieval smoke enables it only in its derived run settings; verifier retrieval still applies public-address, DNS, redirect and download safeguards.

## Expenditure receipts

OpenAI/Router completion totals already include reasoning tokens. `reasoning_tokens` is stored as a breakdown and **not added again** to output totals. Standard-rate estimated costs and provider-reported `usage.cost` are retained separately, including costs from responses that fail schema validation before recovery. OpenRouter costs are recorded when returned; OpenAI responses commonly supply token counts without a dollar charge, which remains an estimate.

UsageRecord uses `reported` only for fully actual/reported totals. Mixed or incompletely priced work stays `estimated`; `details.actual_known_cost` and the export's `actual_provider_reported_components` retain known actual components without mislabeling the entire task. Failed provider receipts are also archived as audit events before an outer workflow retry can replace the current operation record; actual-cost exports count each archived failure and successful receipt once. The budget-accounted total may conservatively charge the full allocation when worker/search cost coverage is incomplete. Unknown Tavily credit-to-dollar cost is not fabricated or classified as an actual dollar charge.

## Unpaid commands

```sh
uv run research-engine doctor --profile balanced
uv run research-engine models check --profile economy
uv run research-engine models check --profile balanced
uv run research-engine models check --profile deep
uv run research-engine models check --profile balanced --catalogue --output docs/catalogues/verified-models.json
uv run research-engine smoke plan --stage connectivity --profile economy --budget-usd 5
uv run research-engine smoke plan --stage retrieval --profile balanced --budget-usd 10
make check
make test-integration
```

`--catalogue` uses unpaid GET requests only. Local `models check`, doctor, smoke plan and default tests never invoke inference or paid search. Credentials are present, but Tavily search functionality and inference-time schema quality remain untested pending authorization.

## Paid smoke commands — prepared, not executed

First inspect the plans above. After explicitly authorizing each stage:

```sh
# Stage 1: two providers, reasoning parameters, strict structured output and persisted usage.
uv run research-engine smoke run --stage connectivity --profile economy --budget-usd 5 --allow-paid

# Stage 2: GPT Researcher + Tavily retrieval over official Python docs,
# extraction, original-source verification and PostgreSQL evidence persistence.
uv run research-engine smoke run --stage retrieval --profile balanced --budget-usd 10 --allow-paid
```

Each command creates a fresh infrastructure-only project/run, reserves its allocation, records explicit authorization and returns project/run UUIDs. Retrieval is limited to one task, one wave, depth/breadth 1, no follow-ups, one worker, a five-minute worker timeout and a ten-minute scheduling duration. Its question concerns `asyncio.run()` on `docs.python.org`; it contains no agricultural subject matter. It fails if no verified evidence is persisted. Model behavior can still request human review, which is visible in the run/review register.

Inspect or export returned IDs:

```sh
uv run research-engine run status RUN_UUID
uv run research-engine budget show PROJECT_UUID
uv run research-engine export PROJECT_UUID --format json --output artifacts/live-smoke.json
uv run research-engine export PROJECT_UUID --format markdown --output artifacts/live-smoke.md
```

Do not run both smoke commands, `models check --connect`, or optional live pytest tests merely to inspect configuration. `models check --connect` is an explicit $5 two-provider paid smoke alias; it is no longer an unbudgeted loop over every agent. Every repeated paid command creates a new allocation and can incur additional expenditure.

## Proposed spending stages

`config/spending-stages.yaml` records proposals, all initially unauthorized, with automatic progression disabled:

| Stage | Proposed USD |
|---|---:|
| Connectivity/compatibility | 5 |
| GPT Researcher quality validation | 10 |
| Adaptive multi-agent pilot | 25 |
| Model comparison/tuning | 25 |
| Full business investigation | 150–300 |
| Justified additional investigations | 100–200 |

Only the two smoke stages have dedicated execution commands here. Later stages need separate authorization and deliberate project/budget configuration. Selecting a profile does not approve a stage or authorize the full investigation.

## Observed unpaid verification

- 113 tests passed with local PostgreSQL enabled; 1 explicitly paid test skipped.
- Database-free default suite: 75 passed, 39 skipped (38 database tests and 1 paid test).
- Ruff lint/format and strict mypy passed. Dependency lock check passed without upgrades.
- All nine model profiles passed current unpaid catalogue/documentation validation; all requested IDs/prices matched.
- Doctor passed with OpenAI, OpenRouter and Tavily credentials present; migration drift check found no changes.
- Smoke planning and refusal without `--allow-paid` were checked without inference or search.
- No paid smoke stage, provider generation, embedding request or agricultural investigation was executed.

The automatic documentation workflow now uses deterministic, milestone-gated templates instead of per-task Synthesis model calls. The Synthesis assignment remains configured for explicitly invoked provider use. See [documentation workflow](documentation-workflow.md).

## Strategic Director timeout and output allowance

Balanced's Director now uses `sol_strategic`: OpenAI GPT-6.2 Sol/high, 900 seconds, 32,768 completion tokens (including reasoning), 100,000 context characters and no automatic retry/fallback. Analyst/worker `sol_high` settings remain unchanged. `workflow.strategic_context_chars: 100000` preserves the full planning context for the initial project. The 1,800-second scheduling duration and $25 project/run budget remain in force. Each full provider attempt must fit the remaining active duration; human-review waiting is excluded. Total elapsed time remains separately visible. See the [failure diagnosis and recovery guide](incidents/2026-12-01-initial-planning-timeout.md).

Structured operation receipts now link exact request artifacts before dispatch and retain safe per-attempt diagnostics on success or failure. Missing timeout usage is never classified as proven zero cost. `run diagnostics RUN_ID` inspects failure causes and live reservation balances without inference. Terminal failed runs require a fresh run with the current configuration.

## Optional comprehensive Balanced configuration

`--profile comprehensive` preserves Balanced model identities, reasoning and research scope while allowing 1,800 seconds per GPT Researcher worker and 7,200 cumulative active seconds. Dedicated `sol_worker` and `luna_worker` profiles isolate worker timeouts from other agents. Both have 600-second model timeouts, zero retries and no fallback. Sol worker output allowance is 32,768 tokens. The shared upstream LLM kwargs therefore resolve consistently to 600 seconds and zero retries. The Director retains `sol_strategic` at 900 seconds. Existing task count, waves, concurrency and $25/$10 monetary limits remain unchanged. This profile is not automatically selected for existing runs. `run configure-recovery` requires an idle paused/review run and records the change without altering project requirements or resetting elapsed active time.

Worker diagnostics persist searches, fetches, local-loader completion, filter and curation events and partial usage in private per-attempt checkpoints. Blank curation falls back to retrieved context. Web/hybrid collection without successful external retrieval or meaningful context fails explicitly; partial narratives remain unverified. No automatic paid retry occurs for classified retrieval failures. For the historical diagnosis, cost breakdown and human-reviewed recovery commands, see [the first-wave incident](incidents/951a9baa-first-wave.md).
