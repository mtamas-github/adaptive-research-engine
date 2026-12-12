"""The research plan: unresolved gaps with stable identities, the work recorded for
each, and the decisions code takes from them (docs/deterministic-execution-audit.md
§9.2–9.4).

- **Gap identity** is code-owned: ``G-`` and a digest of the criterion key and the
  text the gap was first stated with. The assessor sees each criterion's open gaps
  under request-local labels and says which one a gap it reports continues; a gap
  it no longer reports for a criterion it assessed is resolved. An incomplete
  criterion always has at least one gap.
- **Work** for a gap: queued searches and selected links that name it, and child
  investigations (proposed, continued or taking over its criterion). A
  **disposition** records why a gap has no work: human input needed, not publicly
  available, access blocked, no further approach, or the planning limit.
- **Progress** is new verified evidence for the gap's criterion. Each planning of
  a gap counts an attempt; progress resets the count. After ``PLAN_ATTEMPTS``
  plannings without progress the gap is exhausted (planning limit).
- **Status** (``classify``) and **stop** (``stop_reason``) are derived here, from
  stored data only. A gap whose work ran but has not been assessed since is
  pending: it is never planned again before its results are assessed. Research continues while any gap has runnable work or can be
  planned. Nothing but answered criteria makes a run sufficient: exhausted,
  blocked, deferred and human-input gaps end it under their own reasons.
- The plan is saved with each round (run settings) and, for a programme, on its
  investigation task, so a later execution continues it. A new execution clears
  planning-limit dispositions, attempts and continuation suggestions: it has new
  resources and a person may have acted.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from research_engine.pipeline.brief import Brief
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.knowledge import Assessment, EvidenceItem
from research_engine.pipeline.outcome import CriterionStatus, StopReason

PLAN_ATTEMPTS = 3  # plannings of one gap without progress before it is exhausted
LOG_KEPT = 20  # planning log entries kept on the plan
NOT_RESEARCHED = "Not yet researched"
UNSTATED = "Not fully answered; the assessment stated no specific gap"


class Status(StrEnum):
    PENDING = "pending"  # work this execution can run now
    NEEDS_PLANNING = "needs_planning"
    AWAITING_APPROVAL = "awaiting_approval"  # a person decides on a child investigation
    AWAITING_INPUT = "awaiting_input"  # needs information only a person can give
    DEFERRED = "deferred"  # work exists or is possible, but not in this execution
    BLOCKED = "blocked"  # access to the needed source is refused
    EXHAUSTED = "exhausted"  # no further approach, or the planning limit


# Dispositions the planner (or the assessor, for human input) may record.
DISPOSITIONS: Mapping[str, Status] = {
    "needs_human_input": Status.AWAITING_INPUT,
    "blocked": Status.BLOCKED,
    "not_publicly_available": Status.EXHAUSTED,
    "no_further_approach": Status.EXHAUSTED,
    "planning_limit": Status.EXHAUSTED,
}
RESET_EACH_EXECUTION = frozenset({"planning_limit"})

# When nothing can run, the stop names the dependency a person meets first.
STOP_ORDER: tuple[tuple[Status, StopReason], ...] = (
    (Status.AWAITING_APPROVAL, StopReason.AWAITING_APPROVAL),
    (Status.AWAITING_INPUT, StopReason.AWAITING_INPUT),
    (Status.DEFERRED, StopReason.DEFERRED),
    (Status.BLOCKED, StopReason.BLOCKED),
    (Status.EXHAUSTED, StopReason.EXHAUSTED),
)

# Child states (``programme.child_state``) as work for the gaps they serve.
CHILD_STATUS: Mapping[str, Status] = {
    "running": Status.PENDING,
    "authorised": Status.PENDING,
    "proposal_awaiting_decision": Status.AWAITING_APPROVAL,
    "awaiting_authorisation": Status.AWAITING_APPROVAL,
    "awaiting_authorisation_after_failure": Status.AWAITING_APPROVAL,
    "deferred": Status.AWAITING_APPROVAL,
    "blocked": Status.BLOCKED,
}


def gap_id(key: str, text: str) -> str:
    normal = " ".join(text.lower().split())
    return "G-" + hashlib.sha256(f"{key}\n{normal}".encode()).hexdigest()[:8]


@dataclass
class Gap:
    id: str
    criterion_id: str
    key: str
    text: str
    attempts: int = 0  # plannings since the last progress
    evidence: int = 0  # verified evidence for its criterion at the last check
    worked: bool = False  # work for it ran since the last check
    disposition: str = ""
    reason: str = ""


@dataclass(frozen=True)
class ReportedGap:
    """A gap as the assessor reported it: ``continues`` is the id of the open gap it
    restates (None for a new one)."""

    criterion_id: str
    text: str
    continues: str | None = None
    human_input: bool = False


@dataclass
class Plan:
    gaps: dict[str, Gap] = field(default_factory=dict)
    queries: list[Query] = field(default_factory=list)  # queued, not yet sent
    links: dict[str, list[str]] = field(default_factory=dict)  # selected URL -> gap ids
    # Child task id -> {"kind": "proposal" | "continuation", "gaps": [...]}.
    children: dict[str, dict[str, Any]] = field(default_factory=dict)
    log: list[dict[str, Any]] = field(default_factory=list)  # one entry per planning

    def wire(self) -> dict[str, Any]:
        return {
            "gaps": {
                g.id: {k: v for k, v in vars(g).items() if k != "id"} for g in self.gaps.values()
            },
            "queries": [
                {
                    "text": q.text,
                    "language": q.language,
                    "criterion_ids": list(q.criterion_ids),
                    "gap_ids": list(q.gap_ids),
                }
                for q in self.queries
            ],
            "links": self.links,
            "children": self.children,
            "log": self.log[-LOG_KEPT:],
        }

    @classmethod
    def from_wire(cls, value: Mapping[str, Any] | None, *, new_execution: bool = False) -> Plan:
        value = value or {}
        plan = cls(
            gaps={i: Gap(id=i, **g) for i, g in (value.get("gaps") or {}).items()},
            queries=[query(q) for q in value.get("queries") or ()],
            links={u: list(g) for u, g in (value.get("links") or {}).items()},
            children={t: dict(c) for t, c in (value.get("children") or {}).items()},
            log=list(value.get("log") or ()),
        )
        if new_execution:
            for gap in plan.gaps.values():
                gap.attempts, gap.worked = 0, False
                if gap.disposition in RESET_EACH_EXECUTION:
                    gap.disposition, gap.reason = "", ""
            plan.children = {t: c for t, c in plan.children.items() if c["kind"] != "continuation"}
        return plan

    def of(self, criterion_id: str) -> list[Gap]:
        return [g for g in self.gaps.values() if g.criterion_id == criterion_id]


def query(value: Mapping[str, Any]) -> Query:
    """A saved query; ``carried_queries`` of earlier runs have no gap ids."""
    return Query(
        value["text"],
        value["language"],
        tuple(value["criterion_ids"]),
        tuple(value.get("gap_ids") or ()),
    )


def counts(evidence: Iterable[EvidenceItem]) -> Counter[str]:
    return Counter(i for e in evidence for i in e.criterion_ids)


def seed(plan: Plan, brief: Brief, latest: Assessment | None) -> None:
    """Every incomplete criterion of the brief has at least one gap: those of the
    latest assessment, else one for a criterion not yet researched. Idempotent."""
    for criterion in brief.criteria:
        cid, key = criterion.criterion_id, criterion_key(criterion)
        state = latest.states.get(cid) if latest else None
        if state is not None and state.status is CriterionStatus.ANSWERED and not state.stale:
            continue
        if any(g.key == key for g in plan.gaps.values()):
            for gap in plan.gaps.values():
                if gap.key == key:
                    gap.criterion_id = cid  # ids may differ between briefs of one plan
            continue
        texts = list(state.gaps) if state is not None and state.gaps else []
        if not texts:
            texts = [NOT_RESEARCHED if state is None else UNSTATED]
        for text in texts:
            new = Gap(gap_id(key, text), cid, key, text)
            plan.gaps.setdefault(new.id, new)


def observe(
    plan: Plan,
    brief: Brief,
    assessment: Assessment,
    reported: list[ReportedGap],
    evidence: list[EvidenceItem],
) -> None:
    """Apply an assessment: open, restate and resolve gaps, and record progress."""
    keys = {c.criterion_id: criterion_key(c) for c in brief.criteria}
    assessed = {cid for cid, s in assessment.states.items() if not s.stale and cid in keys}
    answered = {
        cid for cid in assessed if assessment.states[cid].status is CriterionStatus.ANSWERED
    }
    kept: set[str] = set()
    for item in reported:
        cid = item.criterion_id
        if cid not in assessed or cid in answered:
            continue
        old = plan.gaps.get(item.continues or "")
        if old is not None and old.criterion_id == cid:
            old.text = item.text
            gap = old
        else:
            gap = plan.gaps.setdefault(
                gap_id(keys[cid], item.text),
                Gap(gap_id(keys[cid], item.text), cid, keys[cid], item.text),
            )
        if item.human_input:
            gap.disposition, gap.reason = "needs_human_input", "the assessment says so"
        kept.add(gap.id)
    for cid in assessed - answered:
        if not any(g in kept for g in (x.id for x in plan.of(cid))):
            new = Gap(gap_id(keys[cid], UNSTATED), cid, keys[cid], UNSTATED)
            kept.add(plan.gaps.setdefault(new.id, new).id)
    for gap in list(plan.gaps.values()):
        if gap.criterion_id in assessed and gap.id not in kept:
            del plan.gaps[gap.id]  # resolved, or its criterion is answered
    found = counts(evidence)
    for gap in plan.gaps.values():
        if gap.criterion_id not in assessment.states:
            continue  # a partial assessment (after a child ran) leaves other gaps as they are
        now = found[gap.criterion_id]
        if now > gap.evidence:
            gap.attempts = 0
            if gap.disposition == "planning_limit":
                gap.disposition, gap.reason = "", ""
        gap.evidence, gap.worked = now, False
    live = set(plan.gaps)
    plan.queries = [q for q in plan.queries if not q.gap_ids or set(q.gap_ids) & live]
    plan.links = {u: g for u, g in plan.links.items() if set(g) & live}


@dataclass(frozen=True)
class Context:
    """What classification needs beyond the plan, computed by the loop."""

    runnable: frozenset[str] = frozenset()  # gaps with work this execution can run now
    deferred: frozenset[str] = frozenset()  # gaps with work only a later execution can run
    child_states: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # gap -> states
    search_values: Mapping[str, str] = field(default_factory=dict)  # criterion id -> value
    can_plan: bool = True


def classify(plan: Plan, context: Context) -> dict[str, Status]:
    result: dict[str, Status] = {}
    for gap in plan.gaps.values():
        children = [
            CHILD_STATUS[s] for s in context.child_states.get(gap.id, ()) if s in CHILD_STATUS
        ]
        if gap.disposition in DISPOSITIONS:
            result[gap.id] = DISPOSITIONS[gap.disposition]
        elif Status.PENDING in children or gap.id in context.runnable or gap.worked:
            result[gap.id] = Status.PENDING  # work to run, or ran and awaits assessment
        elif children:
            result[gap.id] = min(children, key=list(Status).index)
        elif gap.id in context.deferred:
            result[gap.id] = Status.DEFERRED
        elif context.search_values.get(gap.criterion_id) == "none" and gap.attempts:
            result[gap.id] = Status.EXHAUSTED  # the assessor sees no further value
        elif gap.attempts >= PLAN_ATTEMPTS:
            result[gap.id] = Status.EXHAUSTED
        elif context.can_plan:
            result[gap.id] = Status.NEEDS_PLANNING
        else:
            result[gap.id] = Status.DEFERRED
    return result


def stop_reason(statuses: Mapping[str, Status], all_answered: bool) -> StopReason | None:
    """None while any gap has runnable work or can be planned."""
    values = set(statuses.values())
    if Status.PENDING in values or Status.NEEDS_PLANNING in values:
        return None
    if all_answered or not values:
        return StopReason.SUFFICIENT
    return next(reason for status, reason in STOP_ORDER if status in values)


def limit_reached(plan: Plan, statuses: Mapping[str, Status]) -> None:
    """Gaps exhausted by the planning limit get that as their recorded disposition."""
    for gap in plan.gaps.values():
        if (
            statuses.get(gap.id) is Status.EXHAUSTED
            and not gap.disposition
            and gap.attempts >= PLAN_ATTEMPTS
        ):
            gap.disposition = "planning_limit"
            gap.reason = f"no progress after {gap.attempts} planned approaches"


NEXT: Mapping[Status, str] = {
    Status.PENDING: "queued research in this investigation",
    Status.NEEDS_PLANNING: "planning a research approach",
    Status.AWAITING_APPROVAL: "a person's decision on a child investigation",
    Status.AWAITING_INPUT: "information from a person",
    Status.DEFERRED: "an execution that can search and fetch",
    Status.BLOCKED: "access to the source",
    Status.EXHAUSTED: "a new approach or source; none is known",
}


def outstanding(
    plan: Plan, statuses: Mapping[str, Status], brief: Brief
) -> tuple[tuple[str, str, str, str], ...]:
    """(criterion text, gap, status, what it waits for) for every open gap."""
    texts = {c.criterion_id: c.text for c in brief.criteria}
    order = {c.criterion_id: i for i, c in enumerate(brief.criteria)}
    rows = []
    for gap in sorted(plan.gaps.values(), key=lambda g: (order.get(g.criterion_id, 99), g.id)):
        status = statuses.get(gap.id, Status.NEEDS_PLANNING)
        waits = gap.reason or NEXT[status] if gap.disposition else NEXT[status]
        rows.append((texts.get(gap.criterion_id, gap.criterion_id), gap.text, status.value, waits))
    return tuple(rows)
