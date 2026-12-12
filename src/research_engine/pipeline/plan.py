"""Research planning: the one model operation that decides what to research next
(docs/deterministic-execution-audit.md §9.2). Code decides when it runs: when gaps
of the research plan (``pipeline.work``) need planning, or when new unread links
could serve open gaps. It never runs while it could add nothing.

- The request carries the question, every criterion with its current state, the
  gaps (``G1``, ``G2``, ...: criterion, text, earlier search approaches with their
  outcomes, and whether it must be planned now), what this execution can do, the
  bounded background (pending work, the discovery summary, a follow-up's parent
  findings), unread links (``L1``, ...) and, for a programme, its child
  investigations (``I1``, ...). Discovery and links are fitted to the room left.
- The reply gives searches and links (each naming the gaps it serves), child
  proposals and continuations (programmes only), and a disposition for any gap it
  gives no work. Everything is validated in code.
- Every gap that must be planned needs work or a disposition. A reply that leaves
  some out gets one correction request naming them; any still missing are recorded
  as a planning limitation. Each planned gap counts an attempt (``work``).
- The required-language queries generated in code stay independent of the planner.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from research_engine.pipeline.approaches import attempts, criterion_history
from research_engine.pipeline.brief import Mode
from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.follow import Offer, offers, pending_count, record_choices
from research_engine.pipeline.knowledge import Assessment, Knowledge
from research_engine.pipeline.outcomes import fit, load
from research_engine.pipeline.schemas import (
    PlannedQuery,
    ProposedInvestigation,
    ResearchPlan,
)
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.work import Plan, Status

BACKGROUND_CHARS = 14_000  # pending work, discovery and parent findings, at most
HISTORY_CHARS = 8_000  # earlier searches listed under the criteria, at most
HISTORY_SHARE = 6  # and at most 1/HISTORY_SHARE of the planner context; children's research too
LINK_SHARE = 4  # links take at most 1/LINK_SHARE of the planner context
ANSWER_CHARS, GAP_CHARS, GAPS = 300, 200, 3


@dataclass
class Planned:
    """What the loop still has to act on: proposals and continuations, by gap id."""

    proposals: list[tuple[ProposedInvestigation, list[str]]] = field(default_factory=list)
    continuations: list[tuple[str, str, list[str]]] = field(default_factory=list)


def due(statuses: Mapping[str, Status]) -> list[str]:
    return [g for g, s in statuses.items() if s is Status.NEEDS_PLANNING]


async def research_plan(
    stage: Stage,
    view: Stage | None,
    plan: Plan,
    statuses: Mapping[str, Status],
    latest: Assessment | None,
    round_no: int,
) -> Planned:
    """Plan the gaps that need it (and offer new links for the open ones).

    ``stage`` is the whole brief (a programme with its investigations); ``view`` the
    criteria this execution researches itself (None when it researches none)."""
    brief = stage.brief
    required = due(statuses)
    shown_ids = [g for g in plan.gaps if statuses.get(g) is not Status.EXHAUSTED]
    labels = {f"G{i}": g for i, g in enumerate(shown_ids, 1)}
    by_id = {v: k for k, v in labels.items()}
    # Links are offered whenever the mode can follow them (``follow.offers``), even
    # when this execution's fetches are used up: a chosen link stays queued work.
    open_criteria = {plan.gaps[g].criterion_id for g in shown_ids}
    unread = await offers(view, criteria=open_criteria) if view is not None else []
    history = await load(stage.corpus.db, brief.project_id)
    limit = stage.caller.profiles["planner"].max_context_chars
    searched = _searched(
        criterion_history(history, brief, stage.run.run_id, open_criteria, shown_ids),
        min(HISTORY_CHARS, limit // HISTORY_SHARE),
    )
    base = {
        "question": brief.question,
        "criteria": [
            {
                **_criterion(c.criterion_id, c.text, latest),
                **({"searched": searched[c.criterion_id]} if c.criterion_id in searched else {}),
            }
            for c in brief.criteria
        ],
        "required_languages": list(brief.required_languages),
        "jurisdiction": brief.jurisdiction,
        "researched_here": [c.criterion_id for c in view.brief.criteria] if view else [],
        "gaps": [
            {
                "ref": by_id[g.id],
                "criterion_id": g.criterion_id,
                "text": g.text,
                "plan_now": g.id in required,
                "status": statuses.get(g.id, Status.NEEDS_PLANNING).value,
                "approaches": attempts(history, brief, stage.run.run_id, g.id, g.derived_from),
                **({"divided_from_earlier_gap": True} if g.derived_from else {}),
            }
            for g in (plan.gaps[i] for i in shown_ids)
        ],
        "execution": dict(stage.execution),
        **(
            {"investigations": _children(stage.investigations, limit // HISTORY_SHARE)}
            if stage.investigations
            else {}
        ),
        **(
            {"rejected_proposals": [dict(r) for r in stage.rejected_proposals]}
            if _can(stage, "propose_investigations")
            else {}
        ),
        "refs": {
            **dict.fromkeys(labels, "gap"),
            **{str(i["ref"]): "investigation" for i in stage.investigations},
        },
    }
    room = limit - len(canonical(base)) - 200
    extra = await background(stage, min(BACKGROUND_CHARS, max(room - limit // LINK_SHARE, 0)))
    request = {**base, **({"background": extra} if extra else {})}
    request, links = with_links(
        request, unread, min(limit, len(canonical(request)) + limit // LINK_SHARE)
    )
    divisible = frozenset(r for r, g in labels.items() if not plan.gaps[g].derived_from)
    planned = Planned()
    entry: dict[str, Any] = {"round": round_no, "at": _now(), "gaps": len(required)}
    addressed: set[str] = set()
    for attempt in range(2):
        if attempt:
            missing = [by_id[g] for g in required if g not in addressed]
            if not missing:
                break
            request = {
                **request,
                "correction": {
                    "missing_gaps": missing,
                    "reason": "Every gap with plan_now true needs a query, a link, an "
                    "investigation, a continuation or a disposition.",
                },
            }
        try:
            result = await stage.caller.call(
                "planner", request, ResearchPlan, _validator(stage, view, labels, links, divisible)
            )
        except ModelOutputInvalid:
            entry["unusable"] = True
            break
        addressed |= await _apply(stage, view, plan, result.value, labels, links, planned, entry)
    for gap_id in required:
        gap = plan.gaps.get(gap_id)
        if gap is None:
            continue  # divided into narrower gaps, planned next
        gap.attempts += 1
        if gap_id not in addressed and not entry.get("unusable"):
            gap.disposition, gap.reason = "planning_limit", "the planner gave it no work"
            entry["limitations"] = entry.get("limitations", 0) + 1
    for gap_id in addressed - set(required):
        if gap_id in plan.gaps:
            plan.gaps[gap_id].attempts += 1
    plan.log.append(entry)
    return planned


def _searched(by_criterion: Mapping[str, list[str]], budget: int) -> dict[str, list[str]]:
    """The newest earlier searches of each criterion, taken in turn across criteria,
    within ``budget`` characters; an older search is left out before a newer one."""
    kept: dict[str, list[str]] = {c: [] for c in by_criterion}
    used = 0
    for rank in range(max((len(v) for v in by_criterion.values()), default=0)):
        for criterion, lines in by_criterion.items():
            if rank < len(lines) and used + len(lines[rank]) + 3 <= budget:
                kept[criterion].append(lines[rank])
                used += len(lines[rank]) + 3
    return {c: v for c, v in kept.items() if v}


def _children(investigations: tuple[Mapping[str, Any], ...], budget: int) -> list[dict[str, Any]]:
    """The child investigations for the planner, their research within ``budget``
    characters in all: the oldest searches go first, from the child with the most."""
    rows = [{k: v for k, v in i.items() if k != "task"} for i in investigations]
    ran = [r for r in rows if "research" in r]
    for row in ran:
        row["research"] = {**row["research"], "searched": list(row["research"]["searched"])}

    def size() -> int:
        return len(canonical([r["research"] for r in ran]))

    while ran and size() > budget:
        widest = max(ran, key=lambda r: len(r["research"]["searched"]))
        if not widest["research"]["searched"]:
            ran.pop()["research"] = "omitted: no room in this request"
            continue
        widest["research"]["searched"].pop()
        widest["research"]["searches_omitted"] = widest["research"].get("searches_omitted", 0) + 1
    return rows


def _criterion(criterion_id: str, text: str, latest: Assessment | None) -> dict[str, Any]:
    state = latest.states.get(criterion_id) if latest else None
    row: dict[str, Any] = {"id": criterion_id, "text": text}
    if state is not None:
        row["state"] = state.status.value
        row["established"] = state.answer[:ANSWER_CHARS]
        row["further_search_value"] = state.search_value
    return row


def _can(stage: Stage, action: str) -> bool:
    return action in stage.execution.get("available_actions", ())


async def _apply(
    stage: Stage,
    view: Stage | None,
    plan: Plan,
    reply: ResearchPlan,
    labels: Mapping[str, str],
    links: Mapping[str, Offer],
    planned: Planned,
    entry: dict[str, Any],
) -> set[str]:
    """Record a validated reply on the plan; return the gaps it addressed."""
    brief = stage.brief
    known = {c.criterion_id for c in view.brief.criteria} if view else set()
    languages = set(brief.required_languages)
    addressed: set[str] = set()

    def gaps(refs: list[str]) -> list[str]:
        return [labels[r] for r in dict.fromkeys(refs) if r in labels and labels[r] in plan.gaps]

    queued = {(q.text.lower(), q.language) for q in plan.queries}
    for item in reply.queries:
        if not usable(item, known, languages) or not gaps(item.gap_refs):
            continue
        query = to_query(item, known, gaps(item.gap_refs))
        if (query.text.lower(), query.language) not in queued:
            plan.queries.append(query)
            queued.add((query.text.lower(), query.language))
        addressed |= set(query.gap_ids)
        entry["queries"] = entry.get("queries", 0) + 1
    chosen: dict[str, list[str]] = {}
    for choice in reply.follow_links[: len(links)]:
        if choice.ref not in links or not gaps(choice.gap_refs):
            continue
        ids = gaps(choice.gap_refs)
        url = links[choice.ref].url
        chosen[url] = [plan.gaps[g].criterion_id for g in ids]
        plan.links[url] = list(dict.fromkeys([*plan.links.get(url, []), *ids]))
        addressed |= set(ids)
    if links and view is not None:
        await record_choices(view, links.values(), chosen)
        entry["links"] = len(chosen)
    if _can(stage, "propose_investigations"):
        for proposal in reply.investigations:
            planned.proposals.append((proposal, gaps(proposal.gap_refs)))
            addressed |= set(gaps(proposal.gap_refs))
    tasks = {str(i["ref"]): str(i["task"]) for i in stage.investigations if "task" in i}
    for suggestion in reply.continuations:
        if suggestion.ref in tasks:
            ids = gaps(suggestion.gap_refs)
            planned.continuations.append((tasks[suggestion.ref], suggestion.reason.strip(), ids))
            addressed |= set(ids)
    for division in reply.divisions:
        gap_id = labels.get(division.gap_ref)
        if gap_id is not None and plan.divide(gap_id, division.parts):
            addressed.add(gap_id)
            entry["divisions"] = entry.get("divisions", 0) + 1
    for disposition in reply.dispositions:
        gap_id = labels.get(disposition.gap_ref)
        if gap_id is None or gap_id not in plan.gaps:
            continue
        plan.gaps[gap_id].disposition = disposition.kind
        plan.gaps[gap_id].reason = disposition.reason.strip()
        addressed.add(gap_id)
        entry["dispositions"] = entry.get("dispositions", 0) + 1
    return addressed


def _validator(
    stage: Stage,
    view: Stage | None,
    labels: Mapping[str, str],
    links: Mapping[str, Offer],
    divisible: frozenset[str] = frozenset(),
) -> Callable[[ResearchPlan], Validation]:
    """``divisible``: labels of gaps that may be divided (not already parts)."""
    known = {c.criterion_id for c in view.brief.criteria} if view else set()
    languages = set(stage.brief.required_languages)
    tasks = {str(i["ref"]) for i in stage.investigations}
    proposals = _can(stage, "propose_investigations")

    def validate(value: ResearchPlan) -> Validation:
        rejected: list[str] = []
        accepted = 0

        def check(ok: bool, problem: str) -> None:
            nonlocal accepted
            if ok:
                accepted += 1
            else:
                rejected.append(problem)

        def refs_ok(refs: list[str]) -> bool:
            return bool(refs) and all(r in labels for r in refs)

        for q in value.queries:
            check(usable(q, known, languages) and refs_ok(q.gap_refs), f"query {q.text!r}")
        for c in value.follow_links:
            check(c.ref in links and refs_ok(c.gap_refs), f"link {c.ref}")
        for p in value.investigations:
            check(proposals and refs_ok(p.gap_refs), f"investigation {p.question!r}")
        for s in value.continuations:
            check(s.ref in tasks and refs_ok(s.gap_refs), f"continuation {s.ref}")
        for d in value.dispositions:
            check(d.gap_ref in labels, f"disposition {d.gap_ref}")
        for v in value.divisions:
            check(v.gap_ref in divisible, f"division {v.gap_ref}")
        return Validation(accepted=accepted, rejected=tuple(rejected))

    return validate


def to_query(planned: PlannedQuery, known: set[str], gap_ids: list[str]) -> Query:
    ids = tuple(dict.fromkeys(i for i in planned.criterion_ids if i in known))
    return Query(planned.text.strip(), planned.language.strip().lower(), ids, tuple(gap_ids))


def usable(planned: PlannedQuery, known: set[str], languages: set[str]) -> bool:
    """Text, a known criterion, and one of the brief's language codes (any code
    when the brief requires none); the search provider rejects other values."""
    language = planned.language.strip().lower()
    return (
        bool(planned.text.strip())
        and any(i in known for i in planned.criterion_ids)
        and (language in languages if languages else len(language) == 2)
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


async def _parent_findings(knowledge: Knowledge, stage: Stage) -> list[dict[str, Any]]:
    """A follow-up's background: what its parent criteria established and left open.
    Labelled as parent findings; never evidence for the follow-up's criteria."""
    brief = stage.brief
    if not brief.parent_keys:
        return []
    states = await knowledge.latest_states(brief.project_id, brief.parent_keys)
    rows = []
    for criterion in brief.criteria:
        for key in criterion.parents:
            state = states.get(key)
            if state is None:
                continue
            rows.append(
                {
                    "for": criterion.criterion_id,
                    "state": state.status.value,
                    "established": state.answer[:ANSWER_CHARS],
                    "gaps": [gap[:GAP_CHARS] for gap in state.gaps[:GAPS]],
                }
            )
    return rows


async def background(stage: Stage, limit: int = BACKGROUND_CHARS) -> dict[str, Any] | None:
    """Pending work, a follow-up's parent findings and the discovery summary, within
    ``limit`` characters, or None when there is no room."""
    brief = stage.brief
    knowledge = Knowledge(stage.corpus.db)
    parent = await _parent_findings(knowledge, stage)
    value: dict[str, Any] = {
        **({"parent_findings": parent} if parent else {}),
        "pending": {
            "selected_links": await pending_count(stage) if brief.mode is Mode.FULL else 0,
            "passages_not_extracted": len(
                await stage.corpus.unextracted(brief, stage.excluded_documents)
            ),
            "evidence_not_verified": await knowledge.unverified_links(
                brief.project_id, stage.scope_keys
            ),
        },
    }
    while parent and len(canonical({"background": value})) > limit:
        parent.pop()  # the parent background shrinks first
    room = limit - len(canonical({"background": value}))
    if room < 1_000:
        return None if len(canonical({"background": value})) > limit else value
    value["discovery"] = fit(await knowledge.discovery(brief, stage.run.run_id), room)
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat()
