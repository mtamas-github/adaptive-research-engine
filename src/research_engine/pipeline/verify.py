"""Verify pending evidence links against their passages (plan §4.2 step 1).

A link is verified only when the verifier confirms support, jurisdiction, scope
and time; otherwise it is rejected with the verdict kept. Links that cannot be
sent, or that the verifier cannot answer even after the correction, are marked
``unverifiable`` rather than left pending.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from research_engine.agents.evidence import EvidenceVerdict, VerificationChoices
from research_engine.pipeline.caller import Validation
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

    def build(group: list[LinkRow]) -> dict[str, Any]:
        labels = [f"E{i}" for i in range(1, len(group) + 1)]
        return {
            "links": [
                {"ref": label, "claim": link.claim, "stance": link.stance, "passage": link.passage}
                for label, link in zip(labels, group, strict=True)
            ],
            "refs": dict.fromkeys(labels, "evidence"),
        }

    limit = stage.caller.profiles["verifier"].max_context_chars
    groups, oversized = batches(pending, build, limit)
    await _unverifiable(stage, oversized, "link exceeds verifier context", summary)
    for group in groups:
        labels = {f"E{i}": link for i, link in enumerate(group, 1)}
        try:
            result = await stage.caller.call(
                "verifier", build(group), VerificationChoices, _validator(set(labels))
            )
        except ModelOutputInvalid:
            await _unverifiable(stage, group, "verifier output unusable", summary)
            continue
        verdicts = {v.evidence_id: v for v in result.value.verdicts if v.evidence_id in labels}
        decided = {
            labels[label].evidence_id: (_passes(v), v.model_dump(mode="json"))
            for label, v in verdicts.items()
        }
        await stage.corpus.save_verdicts(stage.brief.project_id, decided, run_id=stage.run.run_id)
        summary.verified += sum(passed for passed, _ in decided.values())
        summary.rejected += sum(not passed for passed, _ in decided.values())
        summary.unanswered += len(group) - len(decided)  # stay pending for the next round
    return summary


def _validator(labels: set[str]) -> Callable[[VerificationChoices], Validation]:
    def validate(value: VerificationChoices) -> Validation:
        unknown = tuple(v.evidence_id for v in value.verdicts if v.evidence_id not in labels)
        return Validation(accepted=len(value.verdicts) - len(unknown), rejected=unknown)

    return validate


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
        run_id=stage.run.run_id,
        status_if_rejected="unverifiable",
    )
    summary.unverifiable += len(links)
