# Versioned evidence-first processing

Processing version 2 is an explicit continuation of an existing frozen acquisition.
It changes unfinished processing only. Historical runs default to version 1; their
configuration fingerprints and accepted receipts remain compatible.

The native revision service is `services.processing_revision.revise_processing`.
It requires the same idle run/task, checks for uncertain operations, saves the
original settings/hash in an audited compatibility revision, and allows only
approved processing limits and the existing extractor's completion allowance to
change. Source policies, model identities/reasoning, research scope/methodology,
financial ceilings, research-only scope and historical counters remain intact.
No migration or new run/task is needed.

## Processing contract

Models select persistent passage IDs and stance. Application code derives source
and document identities and binds exact hash-checked retained text. There is no
model-generated quotation field. Verification remains independent and checks each
claim/evidence link, authority/original status, scope, date, jurisdiction and stance.
Withheld or missing originals are never eligible supporting evidence.

Extraction validates each item, persists fully valid provisional claims
idempotently, and records scoped per-passage completion. Invalid references are
not silently dropped to accept a claim. Affected passages remain pending.
Explicit incomplete/overflow outputs and token-limit failures split complete
passage batches. A single incomplete passage remains an explicit gap; no evidence
is sampled or clipped. Completed groups are verified incrementally, generally ten
links per request, with a separate verdict and durable state for every link.

Model-output validation has at most two semantic corrections per operation, with
precise field/identifier feedback. Each rejected response, transport dispatch and
usage receipt is retained. Repair operations have distinct durable keys; exhausted
corrections do not automatically restart on recovery. Unrelated work continues.
Infrastructure, permissions and provenance failures are not reclassified as model
mistakes. Raw provider responses are persisted privately before typed validation;
credentials are never part of these artifacts or diagnostics.

## Bounded downstream stages

Complete source metadata is supplied once per document rather than per passage.
Criticism, requirement coverage and reporting pack complete records within the
configured model context. Hierarchical coverage retains every input identifier and
its evidence trace; unsupported evidence cannot satisfy requirements. Operational
applicability identifiers are independently verified and distinct from legal origin.

Unique available, processed, pending and withheld passage counts are separate.
Retention restrictions remain disclosed and participate in material coverage
assessment. A routine passage-only retention notice is not itself proof that every
research requirement is unresolved. Unavailable original text never becomes proof.

Report models select bounded sections of persisted claim IDs, evidence IDs and
exact application-derived classifications. The application renders escaped claim
text, citations, statuses, all unresolved requirements and the evidence register.
Models cannot introduce uncited factual prose or promote unsupported findings.
If model, time or budget capacity is exhausted, deterministic rendering returns a
usable partial report with all persisted findings and a truthful stop reason.

Follow-up query queues, rounds, processing state and completed operations are
persisted. Recovery reuses successful searches and extraction/verifier receipts,
restoring cached imported documents before their processing receipts. Writer child
checkpoints survive temporary-directory cleanup and cancellation; known usage is
transferred to settlement rather than discarded. The V2 section writer uses the
same durable direct-provider operation/receipt path as other structured agents.

Budget preflight prices actual packed requests conservatively at standard rates,
retains maximum output and bounded transport retries, and includes billed failed
responses. It blocks additional spending when dispatched usage is unresolved and
reserves decreasing capacity for downstream verification/coverage/reporting. All
reservations and settlement remain within the existing hierarchical budgets.

## Approved continuation configuration

| Setting | Effective value |
| --- | ---: |
| `acquisition.processing_version` | 2 |
| `acquisition.batch_chars` | 28,000 |
| Extractor output tokens | 8,192, supported by retained unpaid provider documentation |
| `acquisition.semantic_correction_attempts` | 2 maximum |
| `acquisition.max_model_calls` | 240 cumulative |
| `research.timeout` | 10,800 active seconds, cumulative |
| `limits.max_seconds` | 14,400 active seconds, cumulative |
| Financial limits | Unchanged |
| Research-only mode and source policies | Unchanged |

An extraction-only clone of the existing Luna/low profile provides the larger
completion allowance. Planner and other model assignments remain unchanged.
These limits are ceilings, not requested consumption. Used model calls and active
time remain used. No provider inference or actual investigation is executed by
preparation or unpaid recovery preview.

## Offline validation

Tests import the actual production snapshot into a separately checked local test
database, preserve identifiers, and read historical artifacts through a hash-checked
read-only overlay. All new outputs are explicitly labelled technical simulations.
Original agricultural claims are never promoted by simulated verdicts. The copied
project is removed after validation; simulations cannot select the production DB.

The suite covers all 583 available passages, 574 pending passages and 597 withheld
passages, mixed invalid references, dense multilingual source text, overflow,
verification failures, large coverage/report inputs, bad citations, follow-up query
recovery, independent budgets, durable cancellation and settlement. Model usage is
scaled from actual packed JSON rather than an idealized fixed 100/40 token receipt.
External networking is blocked during validation.

Evidence for the existing regulatory continuation, state preservation and exact
commands: [processing revision readiness](recovery/processing-v2-7b3a56db/README.md).
