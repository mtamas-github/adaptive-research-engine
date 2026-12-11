"""One logical assessment per round over all criteria (plan §5.3).

- Evidence selection is pure: criteria are grouped by a minimum per criterion (all
  opposing evidence, then ``SUPPORT_CAP`` supporting links spread across documents);
  each request is then filled with more of every criterion's ranked evidence up to
  the assessor context, leaving room for the discovery summary. Each criterion says
  how much of its verified evidence was left out.
- Criteria are packed into groups that fit the assessor context; one dispatch each.
  A criterion that cannot fit alone, is missing from the reply, or comes back with
  unknown references keeps its previous state, marked stale. Criteria are never dropped.
- "Answered" needs at least one cited supporting link; otherwise it is downgraded
  to partial in code, so opposing-only evidence never answers a criterion. A state
  that cites nothing is unanswered.
- The request also carries a discovery summary (source scope, searches with their
  outcomes, sites with their outcomes and cooling, refused hosts) for planning
  searches; it is never evidence. Under context pressure it is shrunk
  (``outcomes.fit``), keeping the newest searches and cooling sites, not dropped.
- In full mode it also carries unread links (``pipeline.follow``) for choosing
  what to open next; they are never evidence. Evidence is filled first, under a
  budget that keeps a small floor (``LINK_FLOOR`` of the context, at most what the
  links need) for links; links then take whatever room is left, and the complete
  serialized request is measured against the context limit.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from research_engine.pipeline.brief import Brief, Criterion
from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.extract import reference_date
from research_engine.pipeline.follow import SELECT_LIMIT, Offer, offers, record_choices
from research_engine.pipeline.knowledge import Assessment, EvidenceItem, Knowledge, signature
from research_engine.pipeline.outcome import NOT_ASSESSED, CriterionState, CriterionStatus
from research_engine.pipeline.outcomes import fit
from research_engine.pipeline.packing import batches
from research_engine.pipeline.plan import to_query, usable
from research_engine.pipeline.schemas import (
    CriterionAssessment,
    ProgrammeAssessment,
    ProposedInvestigation,
    RoundAssessment,
)
from research_engine.pipeline.stage import Stage

SUPPORT_CAP = 12
LINK_FLOOR = 10  # links are guaranteed at most 1/LINK_FLOOR of the assessor context


@dataclass(frozen=True)
class AssessmentOutcome:
    assessment: Assessment
    next_queries: list[Query]
    # Programme briefs in propose mode: child investigations the assessor proposed,
    # existing children it suggests continuing (task id, reason), and why it proposed
    # nothing when it says so.
    proposals: list[ProposedInvestigation] = field(default_factory=list)
    continuations: list[tuple[str, str]] = field(default_factory=list)
    proposal_notes: list[str] = field(default_factory=list)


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
    stage: Stage, knowledge: Knowledge, previous: Assessment | None
) -> AssessmentOutcome:
    evidence = await knowledge.evidence(stage.brief)
    limit = stage.caller.profiles["assessor"].max_context_chars
    # The discovery summary is shrunk, never dropped, to at most a quarter of the
    # context (``outcomes.fit``), so evidence keeps the rest.
    discovery = fit(await knowledge.discovery(stage.brief, stage.run.run_id), limit // 4)
    unread = await offers(stage)
    # Extra evidence leaves room for the discovery summary, which plans the next
    # searches, and a small floor for unread links; criteria are still grouped by
    # the full limit.
    budget = (
        limit
        - min(len(canonical({"discovery": discovery})), limit // 4)
        - min(len(canonical({"unread_links": link_wire(unread)})), limit // LINK_FLOOR)
    )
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
                budget,
            )
        return chosen[key]

    def build(group: list[Criterion]) -> dict[str, Any]:
        return request(group, minimum(group))

    def request(group: list[Criterion], selected: list[EvidenceItem]) -> dict[str, Any]:
        body = assessment_request(stage.brief, group, selected, evidence, reference_date(stage))
        if stage.execution:  # programme runs only
            body["execution"] = dict(stage.execution)
        if stage.investigations:
            body["investigations"] = [
                {k: v for k, v in i.items() if k != "task"} for i in stage.investigations
            ]
            labels = {str(i["ref"]): "investigation" for i in stage.investigations if "ref" in i}
            body["refs"] = {**body["refs"], **labels}
        if propose and stage.rejected_proposals:
            body["rejected_proposals"] = [dict(r) for r in stage.rejected_proposals]
        return body

    programme = stage.brief.programme
    propose = programme is not None and programme.decomposition == "propose"
    schema: type[RoundAssessment] = ProgrammeAssessment if propose else RoundAssessment
    proposals: list[ProposedInvestigation] = []
    tasks = {str(i["ref"]): str(i["task"]) for i in stage.investigations if "task" in i}
    continuations: dict[str, str] = {}
    notes: list[str] = []
    groups, oversized = batches(list(stage.brief.criteria), build, limit)
    states = {c.criterion_id: stale_state(previous, c.criterion_id) for c in oversized}
    next_queries: list[Query] = []
    languages = set(stage.brief.required_languages)
    shown: dict[str, Offer] = {}
    link_choices: dict[str, list[str]] = {}
    for group in groups:
        labels = {f"E{i}": e for i, e in enumerate(items(group), 1)}
        ids = {c.criterion_id for c in group}
        body, links = with_links(
            _with(request(group, items(group)), discovery, limit), unread, limit
        )
        shown.update((o.url, o) for o in links.values())
        try:
            result = await stage.caller.call(
                "assessor", body, schema, _validator(ids, set(labels), set(links))
            )
        except ModelOutputInvalid:
            states.update({i: stale_state(previous, i) for i in ids})
            continue
        if isinstance(result.value, ProgrammeAssessment):
            proposals.extend(result.value.investigations)
            for suggestion in result.value.continuations:
                if suggestion.ref in tasks:  # unknown labels are ignored
                    continuations.setdefault(tasks[suggestion.ref], suggestion.reason.strip())
            if result.value.proposal_note.strip():
                notes.append(result.value.proposal_note.strip())
        for choice in [c for c in result.value.follow_links if c.ref in links][:SELECT_LIMIT]:
            picked = link_choices.setdefault(links[choice.ref].url, [])
            picked.extend(i for i in choice.criterion_ids if i in ids)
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
    if shown:
        await record_choices(stage, shown.values(), link_choices)
    ordered = {c.criterion_id: states[c.criterion_id] for c in stage.brief.criteria}
    return AssessmentOutcome(
        Assessment(ordered, signature(evidence)),
        next_queries,
        proposals,
        list(continuations.items()),
        notes,
    )


def link_wire(unread: list[Offer]) -> list[dict[str, Any]]:
    return [o.wire(f"L{i}") for i, o in enumerate(unread, 1)]


def with_links(
    request: dict[str, Any], unread: list[Offer], limit: int
) -> tuple[dict[str, Any], dict[str, Offer]]:
    """Add as many unread links, in offer order, as keep the whole request within
    ``limit`` characters; return the request and the links it carries by label."""
    if not unread:
        return request, {}
    wire = link_wire(unread)
    low, high = 0, len(unread)
    while low < high:  # the largest prefix that fits
        middle = (low + high + 1) // 2
        if len(canonical(_linked(request, wire[:middle]))) <= limit:
            low = middle
        else:
            high = middle - 1
    if low == 0:
        return request, {}
    return _linked(request, wire[:low]), {
        w["ref"]: o for w, o in zip(wire[:low], unread, strict=False)
    }


def _linked(request: dict[str, Any], links: list[dict[str, Any]]) -> dict[str, Any]:
    refs = {**request["refs"], **{w["ref"]: "link" for w in links}}
    return {**request, "unread_links": links, "refs": refs}


def assessment_request(
    brief: Brief,
    group: list[Criterion],
    selected: list[EvidenceItem],
    evidence: list[EvidenceItem],
    today: str | None,
) -> dict[str, Any]:
    """The assessor request for ``group`` with ``selected`` evidence (no discovery)."""
    ids = {c.criterion_id for c in group}
    labels = [f"E{i}" for i in range(1, len(selected) + 1)]
    shown = set(selected)
    return {
        "criteria": [
            {
                "id": c.criterion_id,
                "text": c.text,
                # Verified evidence for this criterion not included in this request.
                "omitted": sum(
                    c.criterion_id in e.criterion_ids and e not in shown for e in evidence
                ),
            }
            for c in group
        ],
        "languages": list(brief.required_languages),
        "reference_date": today,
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


def claim_context(item: EvidenceItem) -> dict[str, str]:
    """The claim's own date and units, when the extractor recorded them."""
    return {k: v for k, v in (("time_period", item.time_period), ("units", item.units)) if v}


def _with(request: dict[str, Any], discovery: dict[str, Any], limit: int) -> dict[str, Any]:
    """Add the discovery summary, shrunk to the room left if need be; criteria and
    evidence come first."""
    extended = {**request, "discovery": discovery}
    if len(canonical(extended)) <= limit:
        return extended
    room = limit - len(canonical(request))
    if room > 0:
        extended = {**request, "discovery": fit(discovery, room)}
        if len(canonical(extended)) <= limit:
            return extended
    return request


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


def _cites_label(text: str, labels: dict[str, EvidenceItem]) -> bool:
    """Request-local labels mean nothing in a report."""
    return any(token in labels for token in re.findall(r"\bE\d+\b", text))


def _problem(row: CriterionAssessment, ids: set[str], labels: dict[str, Any]) -> str | None:
    if row.criterion_id not in ids:
        return f"unknown criterion {row.criterion_id}"
    unknown = [ref for ref in row.evidence_refs if ref not in labels]
    return f"{row.criterion_id}: unknown evidence {unknown}" if unknown else None


def _validator(
    ids: set[str], labels: set[str], links: set[str] | None = None
) -> Callable[[RoundAssessment], Validation]:
    def validate(value: RoundAssessment) -> Validation:
        known = dict.fromkeys(labels)
        problems = [_problem(r, ids, known) for r in value.criteria]
        accepted = len(problems) - sum(map(bool, problems))
        problems += [
            f"unknown link {c.ref}" for c in value.follow_links if c.ref not in (links or ())
        ]
        rejected = tuple(p for p in problems if p)
        return Validation(accepted=accepted, rejected=rejected)

    return validate
