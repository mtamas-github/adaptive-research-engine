# Evidence-first adaptive acquisition

Implemented 2026-12-02. This is Option B: the engine owns acquisition and evidence;
GPT Researcher remains the external-context report writer. No paid validation or
agricultural investigation was executed during implementation.

## Execution flow

The approved versioned production correction for unfinished processing is described
in [processing version 2](production-processing-v2.md). Historical receipts and
version-1 configuration identities remain intact; activation is an explicit audited
compatibility revision rather than a new investigation.

Extracted PDF/HTML/plain text is normalized before passage segmentation, hashing,
offset calculation and PostgreSQL persistence: U+0000 becomes U+FFFD, preserving
Unicode character offsets. Provenance records transformation version, original
and normalized text hashes, and per-passage replacement offsets. Raw bytes/hashes
and source permissions are unchanged. Content-local parser/encoding rejections
produce inaccessible retrieval receipts; infrastructure and provenance failures
still stop processing. Structured evidence containing NUL is rejected before
persistence. No new configuration option is required.

`run recover-acquisition RUN TASK` previews the existing stage recovery. Applying
it requires `--apply --allow-paid`; completed input/search/plan/retrieval receipts
are reused. Summaries count actual newly dispatched provider calls, including
standalone-writer checkpoint calls, rather than returning a fixed zero. Pending
research-only review context is refreshed with an immutable audit of its previous
context. See [the PDF persistence and settlement recovery](recovery/pdf-persistence-7b3a56db/README.md).

1. Freeze the assigned question, complete trusted methodology, evidence policy,
   criteria, scope, imported-document hashes and historical knowledge projection.
   Preserve the complete historical projection in an artifact; its model-facing
   navigation view is explicitly bounded. Original passages are never compressed.
2. Luna/low drafts typed queries mapped to requirement IDs, with language,
   jurisdiction, source type, supporting/disconfirming intent and domain policy.
3. The engine normalizes equivalent requests and executes Tavily explicitly.
   Search responses and parameters are operation receipts. Compatible project-local
   cached results have zero incremental cost. Preferred domains boost search;
   mandatory domains restrict search and every retrieval redirect.
4. SafeRetriever downloads originals with the existing URL validation, public DNS
   checks, pinned connections, redirect checks, size bounds and environment-proxy
   isolation. Rejected/inaccessible destinations become source-level receipts.
5. Immutable document versions and contiguous passages preserve provenance.
   Full bytes require explicit permission. Passage-only rules impose a total
   per-document allowance. Without permission, retain hashes/metadata and mark
   passages withheld; neither a search snippet nor a generated report substitutes
   for original evidence. `research.preserve_sources` grants no rights here.
6. Luna/low extracts from complete, bounded passage batches, including material
   beyond the old report-prefix limits. Every supplied passage needs a processing,
   materiality and actual-language assessment. Claims preserve jurisdiction, period,
   units and denominator. Unknown IDs or nonmatching excerpts reject the whole
   batch before knowledge writes. Equivalent task-local claims are deduplicated.
7. The existing strong verifier examines each eligible original passage using
   persistent IDs. Imported empirical assertions and inferences cannot become
   independently verified evidence. Verification requires an eligible original (primary or unclassified authority),
   independent original-source validation, exact permitted retained text, and matching
   scope/date/jurisdiction. Secondary reports are ineligible; a licence-class rule
   does not establish primary authority or independence.
8. Terra/medium assesses each requirement semantically. Deterministic guards also
   require independent corroboration, configured languages/jurisdictions,
   disconfirmation and processing coverage. Counts alone never establish completion.
   Material gaps generate targeted new queries. Repeated queries cannot spin the
   loop. Human questions, resource ceilings or unresolved gaps return partial status.
9. GPT Researcher's installed `write_report(ext_context=...)` writes from the
   collected evidence bundle in a standalone subprocess. It does not call
   `conduct_research`, search or curation. SDK retries are disabled and a callback
   blocks a second model dispatch, including upstream report-prompt fallback.
   Citations must resolve to registered `[E:uuid]` / `[P:uuid]` references. Unknown
   URLs/IDs fail validation. The engine appends the exact source register.
10. In the normal commercial workflow, complete investigations enter criticism, analysis, human approval and
    versioned-documentation workflows. Partial investigations remain blocked with
    explicit coverage gaps. Technical failures are classified for technical recovery;
    they are not negative evidence about a business opportunity.

## Optional research-only workflow

Set `workflow.research_only: true` in a frozen execution configuration. The default
is false, preserving existing runs. This switch deterministically blocks commercial
Decision Analyst, Director and strategic synthesis dispatch. Factual criticism uses
the existing strong critic model with `critic_research_only.txt`; its evidence gaps
feed coverage and targeted acquisition before factual report synthesis. Evidence,
findings and explicit contradictions persist. Completed and partial investigations
produce configurable investigation/domain documentation and a factual human review;
automatic strategic documents and business recommendations are excluded.

Native `run prepare-research PROJECT TASK --configuration JSON --note TEXT --apply`
creates a genuine history-preserving retry and linked run from an approved initial
plan, with a pending source-policy review. Without `--apply` it previews only.
Existing question, criteria, evidence requirements, run counters, ledger and business
specification are preserved. Only the scoped retry is dispatchable. Policy approval
is an audited review action, distinct from business approval and permission to spend.
The native budget check temporarily tests the full allocation and rolls it back;
no reservation is held during human waiting. Search contingency stays inside the
approved allocation. The factual critic also counts toward call/time/cost ceilings.

Separate private `research/` and metadata-oriented `technical/` exports are generated
after processing. `run export-research RUN --output DIRECTORY` regenerates them from
persisted records without models. Restricted redistribution exports withhold raw
narratives and restricted original fields; generated prose still needs publication
review. An absent narrative is explicitly unavailable, never reconstructed.

## Minimal reviewed source policy

`SourcePermission` separates `access`, `processing`, `quotation`, `full_document`,
`passages` and `redistribution`, with `review_status: pending|trusted`, path scope,
exclusions, known restriction markers, attribution and published terms references.
Existing trusted rules remain compatible. Native dispatch rejects pending policy.
Access denials apply before every fetch and redirect; SSRF, URL, pinned public DNS,
size and redirect protections remain mandatory. Document-specific restriction
markers hold the body/passages before persistence. These are reviewed policy
controls, not an automated copyright/ownership assessment.

New domains can use an explicitly reviewed licence class (`domain: '*'` plus exact
`license_urls`) when the publisher declares that licence in HTTP `Link: rel=license`
or HTML-head metadata. Arbitrary body links do not qualify. Known explicit source
restrictions override these classes. Permission does not establish primary authority,
independent corroboration or clearance of third-party/privacy rights. Without a
permitted processing rule, keep leads/version hashes and limitations, withhold the
body/passages and leave claims unverified. Full retention and quotation are separate:
a permitted retained original does not automatically authorize quoting/exporting it.
Policy expansions after execution starts require an audited continuation/version.

The actual agricultural configuration, published terms, live blockers and commands
are in [the continuation guide](../projects/agricultural-investment/continuation/regulatory-evidence-first/README.md).
No agricultural business structures are hardcoded into the engine.

## Configuration and contracts

`config/acquisition.yaml` and `AcquisitionConfig` define validated generic settings.
The generated JSON schema is `docs/schemas/acquisition.schema.json`. Per-project
`research_config.acquisition_scope` and `acquisition_permissions` override the
corresponding generic scope and permission rules. Role-specific trusted instruction
extensions use `agent_instructions.acquisition_{planner,extractor,coverage,writer}`.
Prompt templates are `src/research_engine/prompts/acquisition_*.txt`.

New Economy, Balanced, Deep and Comprehensive runs opt in through their execution
profiles. Existing frozen runs default to `enabled: false`; they are never silently
converted. Existing project/run/task budget and workflow limits remain effective.

| Setting | Generic default |
| --- | --- |
| Search depth / results | advanced / 10 |
| Acquisition rounds / queries / queries per round | 6 / 48 / 8 |
| Successfully acquired sources / fetch candidates | 80 / 240 |
| Processed passages / passage characters / extraction batch characters | 1,000 / 2,400 / 14,000 |
| Model calls / search attempts per request | 160 / 1 |
| Search cache lifetime / PDF page cap | 3,600 seconds / 2,000 pages |
| Planner / extractor | `luna_low`, low reasoning |
| Coverage / verifier | `terra_medium`, medium reasoning |
| Writer | `sol_high`, high reasoning; Comprehensive uses `sol_worker` |

Configured source/round/call/context limits are safeguards, not evidence-quality
targets. Exhaustion leaves explicit partial coverage and retained unfinished material.
Methodology, evidence requirements and minimum independent sources are preserved.
Strong Director, critic, analyst and approval policies remain unchanged. Premium
escalation is never enabled by acquisition.

`research.timeout` bounds cumulative acquisition/verification operation time for an
investigation (Comprehensive: 1,800 seconds); completed and failed operation durations
survive stage recovery. `limits.max_seconds` bounds cumulative active workflow time
(Comprehensive: 7,200 seconds). Recovery resets neither allowance. Model dispatch
requires enough time for its configured attempt. `research.source: local` prohibits
web search and external retrieval; explicitly choose `web` or `hybrid` for external
evidence.

Example **only after reviewing the rights and authority of the actual source**:

```yaml
acquisition_scope:
  languages: [en, hu, ro]
  jurisdictions: [Hungary, Romania]
  preferred_source_types: [original legislation, official register]
  preferred_domains: [official.example.org]
  restricted_domains: []
  known_original_urls: []
acquisition_permissions:
  - domain: official.example.org
    full_document: false
    passages: true
    max_passage_chars: 8000
    permission_basis: "Reviewed source-specific quotation permission and its scope"
    authority: primary
    independence_group: publishing-authority
```

A hostname does not prove authority or independence. These classifications require
trusted project policy. Independence groups identify publishers/original origins,
not merely different domains. `preferred_domains` never implies a mandatory allowlist.
Language hints do not prove retrieved language; coverage uses passage assessments too.
Tavily parameters were checked against the provider's
[Python implementation](https://github.com/tavily-ai/tavily-python/blob/master/tavily/tavily.py).

## Persistent data and recovery

Migration `e01a48b7c531` is additive: two new tables and nullable `evidence.passage_id`.
No previous findings, reports, ledger records or task history are rewritten.

```text
Source → AcquisitionDocument(raw/text/policy hashes, retrieval date)
       → SourcePassage(version, offsets, exact permitted text/hash)
       → Claim → Evidence(passage_id, exact excerpt, stance)
       → persisted verifier operation/verdict
```

`AcquisitionDocument.original_document_id` links an authorized full copy in the
existing content-addressed document store. A withheld passage has offsets/hash and
an explicit limitation, not invented text. Search/fetch/extraction/verification/
coverage/writer stages each have native durable operation keys and usage receipts.
Artifact reads validate content hashes; extraction references validate provenance
and text. Semantic registry checks run before a model stage is marked completed.
Rejected outputs and their billed usage are retained in artifacts/audit history,
so explicit recovery can retry only that stage. Retry receipt identities remain
monotonic; both rejected and accepted responses are accounted exactly once. Completed operations are reused, and replayed knowledge writes are
idempotent. Run/task/epoch boundaries prevent cross-attempt stage replay.

Preview new-path stage recovery (unpaid):

```bash
.venv/bin/research-engine run recover-acquisition RUN_ID TASK_ID
```

Only after explicit approval of potentially paid unfinished stages:

```bash
.venv/bin/research-engine run recover-acquisition RUN_ID TASK_ID --apply --allow-paid
```

Recovery requires an idle run, compatible frozen configuration, unsuperseded
unresolved task and no uncertain in-flight operation. It retains wave and attempt
counters, prior failure audit events, receipts and accounting; reserves only an
additional bounded processing allocation within all existing ceilings. Human
approval waits remain excluded from active time. An uncertain operation needs
receipt reconciliation before another dispatch.

## Accounting

Every explicit provider attempt records effective profile/settings, finish reason,
request IDs where available, retries, billed output including reasoning tokens and
standard-price estimate. Provider-reported dollars are actual; token-based dollars
are estimated. Tavily reported credits remain priced estimates, not invoice dollars.
Unknown dispatched usage remains unreconciled exposure, with configured contingency.
Missing receipts never imply zero expenditure. Stage receipts own costs; synthesis
does not repeat an aggregate worker charge. Recovery settlements include only
previously unsettled operation receipts. Cached operations cost zero incrementally.
Credentials are environment-only and isolated by provider in the writer subprocess;
request artifacts and logs contain no keys.

## Offline validation

The complete acceptance fixture uses actual `Engine.invoke(mode="live")`, actual
OpenAI SDK serialization/validation, explicit Tavily HTTP transport, SafeRetriever
and a fresh installed GPT Researcher/LangChain subprocess. Recorded HTTP responses
replace external transports. Parent socket/DNS guards allow only local PostgreSQL;
the writer child denies all network. This is not a mocked `agent.generate()` path.

```bash
ARE_TEST_DATABASE_URL=postgresql+asyncpg://research:research@127.0.0.1:55432/research_accounting_tests \
  .venv/bin/pytest -q
.venv/bin/research-engine smoke acquisition-offline \
  --database-url postgresql+asyncpg://research:research@127.0.0.1:55432/research_accounting_tests \
  --output /tmp/evidence-acquisition-offline
```

Only an explicitly isolated local database with `test`/`offline` in its name is
accepted. Fixture records are clearly marked simulated. Archived agricultural
reports are imported as unverified background; fixture verification does not verify
their business claims. The offline report includes source-level rejection, three
languages, normalized-query deduplication, long-document multi-batch processing,
independent source verification, a coverage-driven followup, one writer invocation,
zero curation and complete hierarchical reservation settlement. Regression tests
also cover failed-verifier recovery, permissions, unknown IDs, bounded empty
reasoning responses, cache compatibility and explicit partial/resource-stop outcomes.

## Recorded validation results

The final full unpaid suite passed **216 tests** with **one paid test skipped**.
The only warning is the installed GPT Researcher dependency's upstream
`langchain-community` deprecation. All 18 focused acquisition tests passed.
Ruff lint/format, strict mypy (65 source files), offline dependency-lock validation,
all four profile doctors and the migrated test-schema drift check also passed.

- [Full test output](validation/evidence-first-tests.txt)
- [Offline workflow metrics and simulated accounting](validation/evidence-first-offline.json)
- [Production migration preservation fingerprints](validation/acquisition-production-migration.json)

The additive local production migration preserved **1,385 historical rows across
32 existing tables**, including project specifications, run/task history, findings,
approvals and financial records. No provider calls or business modifications were
performed. The full offline snapshot, operation artifacts and originals are at
`/tmp/evidence-acquisition-offline/` in this workspace session. Verification there
concerns recorded fixture facts, not agricultural business claims.

## Legacy narrow diagnostic — superseded for the agricultural continuation

The user rejected executing this $2 diagnostic. Retained commands below describe an
available historical tool, not the approved continuation. Use the genuine linked
research-only continuation above; do not create a diagnostic task for this project.

### Historical diagnostic configuration

The prepared project-specific files live under
`projects/agricultural-investment/acceptance/`. Permission entries are proposals
marked `PENDING`, not legal determinations. The manifest is deliberately blocked
until source-specific retention/quotation policy is reviewed. Preparing it is
read-only; execution requires `--allow-paid`.

```bash
.venv/bin/research-engine smoke acquisition-plan \
  d17312c7-b359-4d68-84b3-2a324bde786d \
  8caaeb8c-7657-457d-89c1-045d97572ff9 \
  --profile comprehensive --budget 2 \
  --language en --language hu --language ro \
  --jurisdiction Hungary --jurisdiction Romania \
  --permissions projects/agricultural-investment/acceptance/source-permissions.yaml \
  --output projects/agricultural-investment/acceptance/live-acceptance.json
```

After reviewing permissions, regenerating/reviewing the manifest and separately
approving its expenditure, the exact paid command is:

```bash
.venv/bin/research-engine smoke acquisition-run \
  projects/agricultural-investment/acceptance/live-acceptance.json --allow-paid
```

The test uses one existing actual regulatory question and unchanged criteria. It
creates one explicitly identified diagnostic run/task inside the existing $25
project ceiling, with a $2 run/task allocation, 1,800 active seconds, two rounds,
four queries, six sources, 60 passages and 24 model calls. It does not replace the
original task, resume the old run, invoke the Director/critic/analyst or approve any
business decision. Full criteria may remain partial within this diagnostic allowance.
It consumes a project task slot; resource counters are not reset.

At preparation, the existing project limit was **$25**, available scheduling budget
**$7.542619**, active reservations **$0**, and task count **19/20**. The diagnostic
would occupy the twentieth slot. No budget, task count or run allowance was changed.

## Historical agricultural snapshot and general limitations

The task-capacity paragraph below records the original implementation state. The
subsequently authorized research-only continuation raises execution capacity to 30
tasks and adds a linked three-wave allowance without resetting old counters. Its
source policy remains under review and production storage currently blocks setup.
See the continuation guide for current readiness; no live run has been created.

Legacy run `ff97189b-cbe8-41ee-bbf4-55fb2a912f78` remains frozen on the previous
architecture. Its reports and unsupported findings remain provisional history.
This implementation does not relabel them or execute its remaining operations.
After acceptance, continuing with the new path requires an explicitly reviewed
new-run/technical-retry plan and existing supported history-preserving task recovery.
Old runs cannot silently opt into new semantics. Existing wave/task allowances,
dependency rewiring and review state must be considered; none are reset here.
With 19/20 existing tasks, two new history-preserving retry tasks will not fit
under the present ceiling, even before the diagnostic consumes its slot. A future
continuation therefore needs a separately approved task-allowance/technical-plan
decision; this implementation does not raise the ceiling or reset old attempts.

Live provider behavior and research quality remain unvalidated. Dynamic/blocked
websites, image-only PDFs and encrypted/unsupported documents can remain inaccessible;
there is no OCR/browser bypass. Finite document/page/context limits are explicit.
Large coverage or synthesis bundles that exceed an authorized model context stop
partial rather than silently truncate; sectioned synthesis is not implemented.
Equivalent query/claim deduplication is deterministic lexical normalization, not an
unbounded semantic comparison. Authority, independence and permission classifications
need trusted policy and human review. Recovery requires intact database receipts and
content-addressed artifacts. It cannot manufacture absent originals from old reports.
