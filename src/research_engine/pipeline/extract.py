"""Extract claims from retained passages (plan §4.2 step 1).

Passages are sent with request-local labels (P1, P2, …) and bound back in code.
Each passage names its document (D1, …: metadata, never evidence) and the
structural context that applies to it (C1, …: quoted from elsewhere in the same
document version; see ``pipeline.context``). A claim cites passages and may name
the context it relies on; that context is recorded with each evidence link.
Each claim is validated on its own: unknown labels, unknown criteria, no
references, context from a document none of its passages belongs to, passages
from more than one document version, or a request label leaked into the claim
text reject that claim only; the reason is recorded with the dispatch and the
other claims of the reply are kept. A batch the model cannot answer even after
the correction is marked skipped, so it never stays pending forever.

Label leakage is checked deterministically: a token such as ``P3``, ``D1`` or
``C2`` counts only when that exact label was issued in this request and the
same token does not occur in any text the claim may legitimately quote (its
cited passages, their documents' metadata and the context items of those
documents), so identifiers that appear in the source are never rejected.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from research_engine.agents.evidence import ClaimChoice, ExtractionChoices
from research_engine.pipeline.caller import Validation
from research_engine.pipeline.context import Labelled, source_context
from research_engine.pipeline.corpus import ClaimDraft, PassageRow, ReusableClaim
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.packing import batches
from research_engine.pipeline.stage import Stage


def reference_date(stage: Stage) -> str | None:
    day = stage.run.reference_date
    return day.isoformat() if day else None


CHARS_PER_OUTPUT_TOKEN = 4  # input characters per reply token, from live runs
LABEL = re.compile(r"(?<![\w.\-/])[PDC][1-9][0-9]*(?![\w\-/])")


@dataclass
class ExtractSummary:
    reused: int = 0  # verified claims reused for the brief's criteria (follow-ups)
    passages: int = 0
    claims: int = 0
    links: int = 0
    rejected: int = 0
    skipped: int = 0


async def extract(stage: Stage) -> ExtractSummary:
    brief = stage.brief
    pending = await stage.corpus.unextracted(brief, stage.excluded_documents)
    # A follow-up sees claims already verified from these passages for other
    # criteria and may reuse them as they are (no new verification).
    reusable = (
        await stage.corpus.verified_claims(brief, [p.passage_id for p in pending])
        if brief.parent_keys
        else []
    )
    return await _extract(stage, pending, reusable, keep_new=True)


async def reoffer(stage: Stage) -> ExtractSummary:
    """Reintegration only: claims verified for a contributing criterion after their
    passage was already processed for this criterion. They are offered for reuse
    through the same request, with their passages as context; the reply's new claims
    are not kept (the passages were already extracted for this criterion), and the
    offer is recorded so it is made once."""
    passages, reusable = await stage.corpus.reoffers(stage.brief)
    if not reusable:
        return ExtractSummary()
    return await _extract(stage, passages, reusable, keep_new=False)


async def _extract(
    stage: Stage,
    pending: list[PassageRow],
    reusable: list[ReusableClaim],
    *,
    keep_new: bool,
) -> ExtractSummary:
    brief, summary = stage.brief, ExtractSummary()
    criteria = [{"id": c.criterion_id, "text": c.text} for c in brief.criteria]
    sources = await source_context(
        stage.corpus.db, brief.project_id, [p.passage_id for p in pending]
    )

    def offered(group: list[PassageRow]) -> dict[str, ReusableClaim]:
        ids = {p.passage_id for p in group}
        return {f"K{i}": c for i, c in enumerate((c for c in reusable if c.passage_id in ids), 1)}

    def build(group: list[PassageRow]) -> dict[str, Any]:
        labels = [f"P{i}" for i in range(1, len(group) + 1)]
        wire = sources.wire([p.passage_id for p in group])
        passages = []
        for label, p in zip(labels, group, strict=True):
            document, context = wire.passage_refs.get(p.passage_id, (None, []))
            passages.append(
                {
                    "ref": label,
                    "document": document,
                    "locator": p.locator,
                    "context": context,
                    "text": p.text,
                }
            )
        by_passage = {p.passage_id: label for label, p in zip(labels, group, strict=True)}
        claims = offered(group)
        request = {
            "question": brief.question,
            "jurisdiction": brief.jurisdiction,
            "reference_date": reference_date(stage),
            "criteria": criteria,
            "documents": wire.blocks,
            "context": wire.context,
            "passages": passages,
            "refs": {
                **dict.fromkeys(labels, "passage"),
                **wire.refs(),
                **dict.fromkeys(claims, "verified_claim"),
            },
        }
        if claims:
            request["verified_claims"] = [
                {
                    "ref": ref,
                    "passage": by_passage[c.passage_id],
                    "text": c.text,
                    "time_period": c.time_period,
                    "units": c.units,
                }
                for ref, c in claims.items()
            ]
        return request

    profile = stage.caller.profiles["extractor"]
    # Claims grow with the passages sent, so a batch is also bounded by the reply size;
    # a reply cut off at the output limit is unusable JSON.
    limit = min(profile.max_context_chars, profile.max_output_tokens * CHARS_PER_OUTPUT_TOKEN)
    groups, oversized = batches(pending, build, limit)
    for passage in oversized:
        if keep_new:
            await stage.corpus.skip_extraction(brief, passage, "passage exceeds extractor context")
        else:
            await stage.corpus.save_reoffer(brief, [passage], [], reusable)
        summary.skipped += 1
    known = {c.criterion_id for c in brief.criteria}
    for group in groups:
        labels = {f"P{i}": p for i, p in enumerate(group, 1)}
        wire = sources.wire([p.passage_id for p in group])
        validate = _validator(labels, known, wire)
        try:
            result = await stage.caller.call("extractor", build(group), ExtractionChoices, validate)
        except ModelOutputInvalid:
            if keep_new:
                for passage in group:
                    await stage.corpus.skip_extraction(brief, passage, "extractor output unusable")
            else:
                await stage.corpus.save_reoffer(brief, group, [], reusable)
            summary.skipped += len(group)
            continue
        drafts = [
            _draft(claim, labels, wire)
            for claim in result.value.claims
            if not _problem(claim, labels, known, wire)
        ]
        claims = offered(group)
        picks = [
            (claims[r.ref].claim_id, ids)
            for r in result.value.reused_claims
            if r.ref in claims
            and (ids := tuple(dict.fromkeys(i for i in r.requirement_ids if i in known)))
        ]
        if not keep_new:
            summary.links += await stage.corpus.save_reoffer(
                brief, group, picks, list(claims.values()), task_id=stage.run.task_id
            )
            summary.reused += len(picks)
            continue
        summary.links += await stage.corpus.save_extraction(
            brief, group, drafts, task_id=stage.run.task_id, reused=picks
        )
        summary.reused += len(picks)
        summary.passages += len(group)
        summary.claims += len(drafts)
        summary.rejected += len(result.validation.rejected)
    return summary


def _validator(
    labels: dict[str, PassageRow], known: set[str], wire: Labelled
) -> Callable[[ExtractionChoices], Validation]:
    def validate(value: ExtractionChoices) -> Validation:
        problems = [_problem(c, labels, known, wire) for c in value.claims]
        rejected = tuple(p for p in problems if p)
        return Validation(accepted=len(problems) - len(rejected), rejected=rejected)

    return validate


def _problem(
    claim: ClaimChoice, labels: dict[str, PassageRow], known: set[str], wire: Labelled
) -> str | None:
    if not claim.references:
        return f"claim without references: {claim.text[:80]}"
    unknown = [r.passage_id for r in claim.references if r.passage_id not in labels]
    if unknown:
        return f"unknown passage labels {unknown}"
    criteria = [i for i in claim.requirement_ids if i not in known]
    if criteria:
        return f"unknown criterion ids {criteria}"
    unknown = [c for c in claim.context_refs if c not in wire.by_ref]
    if unknown:
        return f"unknown context labels {unknown}"
    cited = {labels[r.passage_id].document_id for r in claim.references}
    if len(cited) > 1:
        return f"claim cites passages of {len(cited)} document versions: {claim.text[:80]}"
    foreign = [c for c in claim.context_refs if wire.by_ref[c].document_id not in cited]
    if foreign:
        return f"context {foreign} is not from the document of a cited passage"
    leaked = leaked_labels(claim, labels, wire)
    if leaked:
        return f"request labels {leaked} in claim text: {claim.text[:80]}"
    return None


def leaked_labels(claim: ClaimChoice, labels: dict[str, PassageRow], wire: Labelled) -> list[str]:
    """Request-local labels written into the claim's own text (see the module notes)."""
    issued = {*labels, *wire.documents.values(), *wire.by_ref}
    found = [t for t in dict.fromkeys(LABEL.findall(claim.text)) if t in issued]
    if not found:
        return []
    cited = [labels[r.passage_id] for r in claim.references]
    documents = {p.document_id for p in cited}
    quotable = [p.text or "" for p in cited]
    quotable += [
        " ".join(str(v) for k, v in block.items() if k != "ref")  # its own label is not text
        for document_id, ref in wire.documents.items()
        if document_id in documents
        for block in wire.blocks
        if block.get("ref") == ref
    ]
    quotable += [i.text for i in wire.by_ref.values() if i.document_id in documents]
    return [t for t in found if not any(_mentions(t, q) for q in quotable)]


def _mentions(token: str, text: str) -> bool:
    return re.search(rf"(?<![\w.\-/]){re.escape(token)}(?![\w\-/])", text) is not None


def _draft(claim: ClaimChoice, labels: dict[str, PassageRow], wire: Labelled) -> ClaimDraft:
    references = {(labels[r.passage_id].passage_id, r.stance) for r in claim.references}
    items = [wire.by_ref[c] for c in dict.fromkeys(claim.context_refs)]
    context = {
        passage.passage_id: tuple(i.record() for i in items if i.document_id == passage.document_id)
        for passage in (labels[r.passage_id] for r in claim.references)
    }
    return ClaimDraft(
        text=claim.text,
        kind=claim.kind,
        criterion_ids=tuple(dict.fromkeys(claim.requirement_ids)),
        jurisdictions=tuple(claim.applicable_jurisdictions),
        time_period=claim.time_period,
        units=claim.units,
        references=tuple(sorted(references, key=str)),
        context={k: v for k, v in context.items() if v},
    )
