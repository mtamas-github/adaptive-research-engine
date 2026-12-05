"""Verify pending evidence links against their passages (plan §4.2 step 1).

A link is verified only when the verifier confirms support, jurisdiction, scope
and time; otherwise it is rejected with the verdict kept. Links that cannot be
sent, or that the verifier cannot answer even after the correction, are marked
``unverifiable`` rather than left pending.

Each link carries its passage, its document's metadata (D1, …) and the structural
context in force at the passage (C1, …), quoted from the same document version with
the locators it came from. The verdict names the context it relied on; the context
offered and relied on is kept with the verdict.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from research_engine.agents.evidence import EvidenceVerdict, VerificationChoices
from research_engine.pipeline.caller import Validation
from research_engine.pipeline.context import Labelled, source_context
from research_engine.pipeline.corpus import LinkRow
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.packing import batches
from research_engine.pipeline.stage import Stage


@dataclass
class VerifySummary:
    verified: int = 0
    rejected: int = 0
    unverifiable: int = 0
    unanswered: int = 0


async def verify(stage: Stage) -> VerifySummary:
    summary = VerifySummary()
    pending = await stage.corpus.pending_links(stage.brief.project_id)
    sources = await source_context(
        stage.corpus.db,
        stage.brief.project_id,
        [link.passage_id for link in pending if link.passage_id],
    )

    def wire_for(group: list[LinkRow]) -> Labelled:
        return sources.wire([link.passage_id for link in group if link.passage_id])

    def build(group: list[LinkRow]) -> dict[str, Any]:
        labels = [f"E{i}" for i in range(1, len(group) + 1)]
        wire = wire_for(group)
        links = []
        for label, link in zip(labels, group, strict=True):
            document, context = (
                wire.passage_refs.get(link.passage_id, (None, []))
                if link.passage_id
                else (None, [])
            )
            links.append(
                {
                    "ref": label,
                    "claim": link.claim,
                    "stance": link.stance,
                    "document": document,
                    "locator": link.locator,
                    "context": context,
                    "passage": link.passage,
                }
            )
        return {
            "documents": wire.blocks,
            "context": wire.context,
            "links": links,
            "refs": {**dict.fromkeys(labels, "evidence"), **wire.refs()},
        }

    limit = stage.caller.profiles["verifier"].max_context_chars
    groups, oversized = batches(pending, build, limit)
    await _unverifiable(stage, oversized, "link exceeds verifier context", summary)
    for group in groups:
        labels = {f"E{i}": link for i, link in enumerate(group, 1)}
        wire = wire_for(group)
        offered = {
            label: wire.passage_refs[link.passage_id][1]
            if link.passage_id in wire.passage_refs
            else []
            for label, link in labels.items()
        }
        try:
            result = await stage.caller.call(
                "verifier", build(group), VerificationChoices, _validator(offered)
            )
        except ModelOutputInvalid:
            await _unverifiable(stage, group, "verifier output unusable", summary)
            continue
        verdicts = {v.evidence_id: v for v in result.value.verdicts if _problem(v, offered) is None}
        decided = {
            labels[label].evidence_id: (_passes(v), _detail(v, offered[label], wire))
            for label, v in verdicts.items()
        }
        await stage.corpus.save_verdicts(stage.brief.project_id, decided, run=stage.run)
        summary.verified += sum(passed for passed, _ in decided.values())
        summary.rejected += sum(not passed for passed, _ in decided.values())
        summary.unanswered += len(group) - len(decided)  # stay pending for the next round
    return summary


def _validator(offered: dict[str, list[str]]) -> Callable[[VerificationChoices], Validation]:
    def validate(value: VerificationChoices) -> Validation:
        problems = tuple(p for p in (_problem(v, offered) for v in value.verdicts) if p)
        return Validation(accepted=len(value.verdicts) - len(problems), rejected=problems)

    return validate


def _problem(verdict: EvidenceVerdict, offered: dict[str, list[str]]) -> str | None:
    if verdict.evidence_id not in offered:
        return verdict.evidence_id
    foreign = [c for c in verdict.context_refs if c not in offered[verdict.evidence_id]]
    if foreign:
        return f"{verdict.evidence_id}: context {foreign} was not offered with this link"
    return None


def _detail(verdict: EvidenceVerdict, offered: list[str], wire: Labelled) -> dict[str, Any]:
    detail = verdict.model_dump(mode="json")
    if offered:
        detail["context_offered"] = [wire.by_ref[c].record() for c in offered]
        detail["context_relied_on"] = [
            wire.by_ref[c].record() for c in dict.fromkeys(verdict.context_refs)
        ]
    return detail


def _passes(verdict: EvidenceVerdict) -> bool:
    return (
        verdict.supported
        and verdict.jurisdiction_matches
        and verdict.scope_matches
        and verdict.time_matches
    )


async def _unverifiable(
    stage: Stage, links: list[LinkRow], reason: str, summary: VerifySummary
) -> None:
    if not links:
        return
    await stage.corpus.save_verdicts(
        stage.brief.project_id,
        {link.evidence_id: (False, {"unverifiable": reason}) for link in links},
        run=stage.run,
        status_if_rejected="unverifiable",
    )
    summary.unverifiable += len(links)
