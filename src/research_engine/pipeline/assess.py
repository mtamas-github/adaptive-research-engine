"""One logical assessment per round over all criteria (plan §5.3). The assessor
evaluates verified evidence and states gaps; it plans nothing
(docs/deterministic-execution-audit.md §9.1).

- Evidence selection is pure: criteria are grouped by a minimum per criterion (all
  opposing evidence, then ``SUPPORT_CAP`` supporting links spread across documents);
  each request is then filled with more of every criterion's ranked evidence up to
  the assessor context. Each criterion says how much of its verified evidence was
  left out.
- Evidence items with the same claim, stance, period and units are sent once, with
  the criteria of all of them and the number of documents behind them; citing the
  entry cites every item, so provenance and criterion links are kept.
- Each criterion carries its open gaps from the research plan (``G1``, ...); the
  assessor says which one each gap it reports continues, so gap identities
  (``pipeline.work``) survive rewording.
- Criteria are packed into groups that fit the assessor context; one dispatch each.
  A criterion that cannot fit alone, is missing from the reply, or comes back with
  unknown references keeps its previous state, marked stale. Criteria are never dropped.
- "Answered" needs at least one cited supporting link; otherwise it is downgraded
  to partial in code, so opposing-only evidence never answers a criterion. A state
  that cites nothing is unanswered.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from research_engine.pipeline.brief import Brief, Criterion
from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.extract import reference_date
from research_engine.pipeline.knowledge import Assessment, EvidenceItem, Knowledge, signature
from research_engine.pipeline.outcome import NOT_ASSESSED, CriterionState, CriterionStatus
from research_engine.pipeline.packing import batches
from research_engine.pipeline.schemas import CriterionAssessment, RoundAssessment
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.work import ReportedGap

SUPPORT_CAP = 12
OPEN_GAPS = 10  # open gaps shown per criterion


@dataclass(frozen=True)
class AssessmentOutcome:
    assessment: Assessment
    # Every gap the assessor reported, with the open gap it continues.
    gaps: list[ReportedGap] = field(default_factory=list)


def ranked(evidence: list[EvidenceItem], criterion_id: str) -> list[EvidenceItem]:
    """A criterion's evidence in selection order: all opposing evidence, then
    supporting evidence one document at a time (round-robin), newest first within a
    document, so later and more specific findings are not crowded out by the first
    links of each document."""
    relevant = [e for e in evidence if criterion_id in e.criterion_ids]
    opposing = [e for e in relevant if e.stance == "opposing"]
    by_document: dict[Any, list[EvidenceItem]] = {}
    for item in reversed(relevant):
        if item.stance == "supporting":
            by_document.setdefault(item.document_id, []).append(item)
    spread: list[EvidenceItem] = []
    depth = max((len(items) for items in by_document.values()), default=0)
    for rank in range(depth):
        spread.extend(items[rank] for items in by_document.values() if rank < len(items))
    return opposing + spread


def select_evidence(evidence: list[EvidenceItem], criterion_id: str) -> list[EvidenceItem]:
    """The minimum a criterion is sent with (used to group criteria into requests)."""
    ordered = ranked(evidence, criterion_id)
    opposing = sum(e.stance == "opposing" for e in ordered)
    return ordered[: opposing + SUPPORT_CAP]


def fill(
    evidence: list[EvidenceItem],
    criteria: list[str],
    size: Callable[[list[EvidenceItem]], int],
    budget: int,
) -> list[EvidenceItem]:
    """Each criterion's minimum, then more of each criterion's ranked evidence, one
    item per criterion in turn, while the request stays within ``budget`` characters.
    Bounded by the assessor context instead of a fixed count."""
    queues = {c: ranked(evidence, c) for c in criteria}
    chosen = list(dict.fromkeys(e for c in criteria for e in select_evidence(evidence, c)))
    taken = set(chosen)
    if size(chosen) > budget:
        return chosen
    positions = dict.fromkeys(criteria, 0)
    open_criteria = list(criteria)
    while open_criteria:
        for criterion in list(open_criteria):
            queue = queues[criterion]
            while positions[criterion] < len(queue) and queue[positions[criterion]] in taken:
                positions[criterion] += 1
            if positions[criterion] >= len(queue):
                open_criteria.remove(criterion)
                continue
            item = queue[positions[criterion]]
            if size([*chosen, item]) > budget:
                open_criteria.remove(criterion)
                continue
            chosen.append(item)
            taken.add(item)
    return chosen


def stale_state(previous: Assessment | None, criterion_id: str) -> CriterionState:
    if previous and criterion_id in previous.states:
        return replace(previous.states[criterion_id], stale=True)
    return CriterionState(criterion_id, CriterionStatus.UNANSWERED, NOT_ASSESSED, stale=True)


async def assess(
    stage: Stage,
    knowledge: Knowledge,
    previous: Assessment | None,
    open_gaps: Mapping[str, list[tuple[str, str]]] | None = None,
) -> AssessmentOutcome:
    """``open_gaps``: per criterion id, the plan's open gaps as (gap id, text)."""
    evidence = await knowledge.evidence(stage.brief)
    limit = stage.caller.profiles["assessor"].max_context_chars
    shown_gaps = {cid: list(g)[:OPEN_GAPS] for cid, g in (open_gaps or {}).items()}
    gap_labels: dict[str, tuple[str, str]] = {}  # label -> (criterion id, gap id)
    for cid, entries in shown_gaps.items():
        for gap_id, _ in entries:
            gap_labels[f"G{len(gap_labels) + 1}"] = (cid, gap_id)
    by_gap = {v: k for k, v in gap_labels.items()}
    chosen: dict[tuple[str, ...], list[EvidenceItem]] = {}

    def minimum(group: list[Criterion]) -> list[EvidenceItem]:
        picked = [e for c in group for e in select_evidence(evidence, c.criterion_id)]
        return list(dict.fromkeys(picked))

    def items(group: list[Criterion]) -> list[EvidenceItem]:
        key = tuple(c.criterion_id for c in group)
        if key not in chosen:
            chosen[key] = fill(
                evidence,
                list(key),
                lambda picked: len(canonical(request(group, picked))),
                limit,
            )
        return chosen[key]

    def gaps_of(group: list[Criterion]) -> dict[str, list[dict[str, str]]]:
        return {
            c.criterion_id: [
                {"ref": by_gap[(c.criterion_id, g)], "text": t}
                for g, t in shown_gaps.get(c.criterion_id, [])
            ]
            for c in group
        }

    def request(group: list[Criterion], selected: list[EvidenceItem]) -> dict[str, Any]:
        return assessment_request(
            stage.brief, group, selected, evidence, reference_date(stage), gaps_of(group)
        )

    groups, oversized = batches(list(stage.brief.criteria), lambda g: request(g, minimum(g)), limit)
    states = {c.criterion_id: stale_state(previous, c.criterion_id) for c in oversized}
    reported: list[ReportedGap] = []
    for group in groups:
        labels = {f"E{i}": m for i, m in enumerate(merge(items(group)), 1)}
        ids = {c.criterion_id for c in group}
        try:
            result = await stage.caller.call(
                "assessor",
                request(group, items(group)),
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
            if row is None:
                continue
            for gap in row.gaps:
                if _cites_label(gap.text, labels):
                    continue
                owner = gap_labels.get(gap.continues or "")
                reported.append(
                    ReportedGap(
                        criterion_id,
                        gap.text.strip(),
                        owner[1] if owner and owner[0] == criterion_id else None,
                        gap.needs_human_input,
                    )
                )
    ordered = {c.criterion_id: states[c.criterion_id] for c in stage.brief.criteria}
    return AssessmentOutcome(Assessment(ordered, signature(evidence)), reported)


def merge(selected: list[EvidenceItem]) -> list[list[EvidenceItem]]:
    """Selected evidence grouped by identical claim, stance, period and units, in
    first-seen order: each group is one request entry."""
    groups: dict[tuple[str, str, str | None, str | None], list[EvidenceItem]] = {}
    for item in selected:
        key = (" ".join(item.claim.lower().split()), item.stance, item.time_period, item.units)
        groups.setdefault(key, []).append(item)
    return list(groups.values())


def assessment_request(
    brief: Brief,
    group: list[Criterion],
    selected: list[EvidenceItem],
    evidence: list[EvidenceItem],
    today: str | None,
    gaps: Mapping[str, list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """The assessor request for ``group`` with ``selected`` evidence."""
    ids = {c.criterion_id for c in group}
    shown = set(selected)
    entries = merge(selected)
    labels = [f"E{i}" for i in range(1, len(entries) + 1)]
    gaps = gaps or {}
    return {
        "criteria": [
            {
                "id": c.criterion_id,
                "text": c.text,
                # Verified evidence for this criterion not included in this request.
                "omitted": sum(
                    c.criterion_id in e.criterion_ids and e not in shown for e in evidence
                ),
                **({"open_gaps": gaps[c.criterion_id]} if gaps.get(c.criterion_id) else {}),
            }
            for c in group
        ],
        "languages": list(brief.required_languages),
        "reference_date": today,
        "evidence": [
            {
                "ref": label,
                "claim": items[0].claim,
                "stance": items[0].stance,
                "criterion_ids": sorted({i for e in items for i in e.criterion_ids if i in ids}),
                **claim_context(items[0]),
                **(
                    {"documents": len({e.document_id for e in items})}
                    if len({e.document_id for e in items}) > 1
                    else {}
                ),
            }
            for label, items in zip(labels, entries, strict=True)
        ],
        "refs": {
            **dict.fromkeys(labels, "evidence"),
            **{g["ref"]: "gap" for entries_ in gaps.values() for g in entries_},
        },
    }


def claim_context(item: EvidenceItem) -> dict[str, str]:
    """The claim's own date and units, when the extractor recorded them."""
    return {k: v for k, v in (("time_period", item.time_period), ("units", item.units)) if v}


def _state(row: CriterionAssessment, labels: dict[str, list[EvidenceItem]]) -> CriterionState:
    cited = [e for ref in dict.fromkeys(row.evidence_refs) for e in labels[ref]]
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
        gaps=tuple(g.text.strip() for g in row.gaps if not _cites_label(g.text, labels)),
        search_value=_search_value(row, status),
        search_value_reason=row.further_search_reason.strip(),
    )


def _search_value(row: CriterionAssessment, status: CriterionStatus) -> str:
    """ "none" for an incomplete criterion needs a stated reason (diminishing returns,
    not publicly documented, original unreachable); without one it counts as "low"."""
    value, reason = row.further_search_value, row.further_search_reason.strip()
    if value == "none" and status is not CriterionStatus.ANSWERED and not reason:
        value = "low"
    return value


def _cites_label(text: str, labels: Mapping[str, Any]) -> bool:
    """Request-local labels mean nothing in a report."""
    return any(token in labels for token in re.findall(r"\b[EG]\d+\b", text))


def _problem(row: CriterionAssessment, ids: set[str], labels: dict[str, Any]) -> str | None:
    if row.criterion_id not in ids:
        return f"unknown criterion {row.criterion_id}"
    unknown = [ref for ref in row.evidence_refs if ref not in labels]
    return f"{row.criterion_id}: unknown evidence {unknown}" if unknown else None


def _validator(ids: set[str], labels: set[str]) -> Callable[[RoundAssessment], Validation]:
    def validate(value: RoundAssessment) -> Validation:
        known = dict.fromkeys(labels)
        problems = [_problem(r, ids, known) for r in value.criteria]
        accepted = len(problems) - sum(map(bool, problems))
        return Validation(accepted=accepted, rejected=tuple(p for p in problems if p))

    return validate
