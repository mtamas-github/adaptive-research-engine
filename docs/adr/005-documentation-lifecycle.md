# ADR 005: Three document levels, extractive templates and a transactional outbox

Status: accepted.

Preserve raw research artifacts and existing project exports, and add stable ProjectDocument identities with immutable DocumentRevision history. ResearchTaskDomain provides domain membership and inherited follow-up scope. Task reports update on completion/dependency changes, domain living documents are checked at wave boundaries, and strategic document types accept only milestone/manual triggers. Project overrides configure types, selectors, sections, templates and milestone policy without domain-specific engine code.

Render persisted findings, claims, exact source passages, opposing evidence and human decisions using immutable Jinja templates. Keep assumptions/inferences/recommendations/contradictions distinct from source-verified facts and explicitly approved human decisions. Append a canonical citation/status register even when a custom presentation omits it. Save the rendered Markdown and JSON research view, template source/hash, selected input/dependency hashes and event provenance as immutable artifacts/revisions.

Remove the previous per-task paid Synthesis call. Automatic documentation has zero model calls; strategic reports consolidate existing decision/evidence records at meaningful milestones. This avoids paying to restate each individual task and avoids allowing model prose to silently become verified knowledge. A future generative writer must be explicitly authorized, funded, validated and attached to the milestone gate rather than task completion.

Queue generation events in the same transaction as completed research/human decisions. Render outside the research transaction, using project locks and savepoints for idempotent event processing. A render failure retains committed findings and paid-call receipts. Skip unchanged fingerprints before rendering/writing, so only affected scopes/types receive revisions. Content-addressed files are atomically published; orphan cleanup after a file/SQL crash remains a separate future maintenance concern.
