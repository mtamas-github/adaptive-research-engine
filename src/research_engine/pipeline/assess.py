"""One logical assessment per round over all criteria (plan §5.3).

- Evidence selection is one pure function: all opposing evidence, then supporting
  evidence spread across distinct documents up to a cap.
- Criteria are packed into groups that fit the assessor context; one dispatch each.
  A criterion that cannot fit alone, is missing from the reply, or comes back with
  unknown references keeps its previous state, marked stale. Criteria are never dropped.
- "Answered" needs at least one cited supporting link; otherwise it is downgraded
  to partial in code, so opposing-only evidence never answers a criterion. A state
  that cites nothing is unanswered.
- The request also carries a discovery summary (searches, retained documents,
  refused hosts, permitted publishers) for planning searches; it is never evidence.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from research_engine.pipeline.brief import Criterion
from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.extract import reference_date
from research_engine.pipeline.knowledge import Assessment, EvidenceItem, Knowledge, signature
from research_engine.pipeline.outcome import NOT_ASSESSED, CriterionState, CriterionStatus
from research_engine.pipeline.packing import batches
from research_engine.pipeline.plan import to_query, usable
from research_engine.pipeline.schemas import CriterionAssessment, RoundAssessment
from research_engine.pipeline.stage import Stage

SUPPORT_CAP = 12


@dataclass(frozen=True)
class AssessmentOutcome:
    assessment: Assessment
    next_queries: list[Query]


def select_evidence(evidence: list[EvidenceItem], criterion_id: str) -> list[EvidenceItem]:
    relevant = [e for e in evidence if criterion_id in e.criterion_ids]
    opposing = [e for e in relevant if e.stance == "opposing"]
    by_document: dict[Any, list[EvidenceItem]] = {}
    for item in relevant:
        if item.stance == "supporting":
            by_document.setdefault(item.document_id, []).append(item)
    spread: list[EvidenceItem] = []
    depth = max((len(items) for items in by_document.values()), default=0)
    for rank in range(depth):
        spread.extend(items[rank] for items in by_document.values() if rank < len(items))
    return opposing + spread[:SUPPORT_CAP]


def stale_state(previous: Assessment | None, criterion_id: str) -> CriterionState:
    if previous and criterion_id in previous.states:
        return replace(previous.states[criterion_id], stale=True)
    return CriterionState(criterion_id, CriterionStatus.UNANSWERED, NOT_ASSESSED, stale=True)


async def assess(
    stage: Stage, knowledge: Knowledge, previous: Assessment | None
) -> AssessmentOutcome:
    evidence = await knowledge.evidence(stage.brief)
    discovery = await knowledge.discovery(stage.brief)

    def items(group: list[Criterion]) -> list[EvidenceItem]:
        chosen = [e for c in group for e in select_evidence(evidence, c.criterion_id)]
        return list(dict.fromkeys(chosen))

    def build(group: list[Criterion]) -> dict[str, Any]:
        ids = {c.criterion_id for c in group}
        selected = items(group)
        labels = [f"E{i}" for i in range(1, len(selected) + 1)]
        return {
            "criteria": [{"id": c.criterion_id, "text": c.text} for c in group],
            "languages": list(stage.brief.required_languages),
            "reference_date": reference_date(stage),
            "evidence": [
                {
                    "ref": label,
                    "claim": e.claim,
                    "stance": e.stance,
                    "criterion_ids": [i for i in e.criterion_ids if i in ids],
                    **claim_context(e),
                }
                for label, e in zip(labels, selected, strict=True)
            ],
            "refs": dict.fromkeys(labels, "evidence"),
        }

    limit = stage.caller.profiles["assessor"].max_context_chars
    groups, oversized = batches(list(stage.brief.criteria), build, limit)
    states = {c.criterion_id: stale_state(previous, c.criterion_id) for c in oversized}
    next_queries: list[Query] = []
    languages = set(stage.brief.required_languages)
    for group in groups:
        labels = {f"E{i}": e for i, e in enumerate(items(group), 1)}
        ids = {c.criterion_id for c in group}
        try:
            result = await stage.caller.call(
                "assessor",
                _with(build(group), discovery, limit),
                RoundAssessment,
                _validator(ids, set(labels)),
            )
        except ModelOutputInvalid:
            states.update({i: stale_state(previous, i) for i in ids})
            continue
        rows = {r.criterion_id: r for r in result.value.criteria if not _problem(r, ids, labels)}
        for criterion_id in ids:
            row = rows.get(criterion_id)
            states[criterion_id] = (
                _state(row, labels) if row else stale_state(previous, criterion_id)
            )
            if row and states[criterion_id].status is not CriterionStatus.ANSWERED:
                next_queries.extend(
                    to_query(q, ids) for q in row.next_queries if usable(q, ids, languages)
                )
    ordered = {c.criterion_id: states[c.criterion_id] for c in stage.brief.criteria}
    return AssessmentOutcome(Assessment(ordered, signature(evidence)), next_queries)


def claim_context(item: EvidenceItem) -> dict[str, str]:
    """The claim's own date and units, when the extractor recorded them."""
    return {k: v for k, v in (("time_period", item.time_period), ("units", item.units)) if v}


def _with(request: dict[str, Any], discovery: dict[str, Any], limit: int) -> dict[str, Any]:
    """Add the discovery summary when it fits; criteria and evidence come first."""
    extended = {**request, "discovery": discovery}
    return extended if len(canonical(extended)) <= limit else request


def _state(row: CriterionAssessment, labels: dict[str, EvidenceItem]) -> CriterionState:
    cited = [labels[ref] for ref in dict.fromkeys(row.evidence_refs)]
    status = CriterionStatus(row.state)
    if status is CriterionStatus.ANSWERED and not any(e.stance == "supporting" for e in cited):
        status = CriterionStatus.PARTIAL
    if not cited:  # discovery outcomes are never evidence
        status = CriterionStatus.UNANSWERED
    return CriterionState(
        criterion_id=row.criterion_id,
        status=status,
        answer=row.answer,
        evidence_ids=tuple(e.evidence_id for e in cited),
        gaps=tuple(g for g in row.gaps if not _cites_label(g, labels)),
    )


def _cites_label(text: str, labels: dict[str, EvidenceItem]) -> bool:
    """Request-local labels mean nothing in a report."""
    return any(token in labels for token in re.findall(r"\bE\d+\b", text))


def _problem(row: CriterionAssessment, ids: set[str], labels: dict[str, Any]) -> str | None:
    if row.criterion_id not in ids:
        return f"unknown criterion {row.criterion_id}"
    unknown = [ref for ref in row.evidence_refs if ref not in labels]
    return f"{row.criterion_id}: unknown evidence {unknown}" if unknown else None


def _validator(ids: set[str], labels: set[str]) -> Callable[[RoundAssessment], Validation]:
    def validate(value: RoundAssessment) -> Validation:
        known = dict.fromkeys(labels)
        problems = [_problem(r, ids, known) for r in value.criteria]
        rejected = tuple(p for p in problems if p)
        return Validation(accepted=len(problems) - len(rejected), rejected=rejected)

    return validate
