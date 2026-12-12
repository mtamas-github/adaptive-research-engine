"""Research planning: the one model operation that decides what to research next
(docs/deterministic-execution-audit.md §9.2). Code decides when it runs: when gaps
of the research plan (``pipeline.work``) need planning, or when new unread links
could serve open gaps. It never runs while it could add nothing.

- The request carries the question, every criterion with its current state, the
  gaps (``G1``, ``G2``, ...: criterion, text, earlier search approaches with their
  outcomes, and whether it must be planned now), what this execution can do, the
  background (pending work, source scope and permissions, a follow-up's parent
  findings, the discovery summary), unread links (``L1``, ...) and, for a
  programme, its child investigations (``I1``, ...).
- Context priorities, deterministic: what is mandatory (question, criteria, scope,
  source permissions, actions, gaps, investigations, pending work) is never left
  out; a request that cannot hold it fails loudly. Research history (each gap's
  approaches, then the children's research, then the criteria's other earlier
  searches) has a reserved share; then unread links; the discovery summary's site
  and search statistics take what is left. Whatever is left out is counted.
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
from research_engine.pipeline.programme import trim_research
from research_engine.pipeline.schemas import (
    PlannedQuery,
    ProposedInvestigation,
    ResearchPlan,
)
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.work import Plan, Status

BACKGROUND_CHARS = 14_000  # the discovery summary's statistics, at most
HISTORY_SHARE = 0.4  # research history is reserved up to this share of the planner context:
APPROACH_SHARE, CHILD_SHARE = 0.5, 0.25  # gaps' approaches, children's research (of history)
GAP_HISTORY_CHARS = 1_500  # one gap's approaches, at most
APPROACH_SEARCHES = 3  # the newest searches listed per approach
LINK_SHARE = 4  # links take at most 1/LINK_SHARE of the planner context
MARGIN = 200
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
    gaps = [plan.gaps[i] for i in shown_ids]
    summary = await Knowledge(stage.corpus.db).discovery(brief, stage.run.run_id)
    base: dict[str, Any] = {
        "question": brief.question,
        "criteria": [_criterion(c.criterion_id, c.text, latest) for c in brief.criteria],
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
                **({"divided_from_earlier_gap": True} if g.derived_from else {}),
            }
            for g in gaps
        ],
        "execution": dict(stage.execution),
        **(
            {
                "investigations": [
                    {k: v for k, v in i.items() if k not in {"task", "research"}}
                    for i in stage.investigations
                ]
            }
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
        "background": await essentials(stage, summary),
    }
    # Research history, within its reserved share (never at the mandatory part's cost).
    reserve = max(min(int(limit * HISTORY_SHARE), limit - len(canonical(base)) - MARGIN), 0)
    approaches = _fit_approaches(
        [attempts(history, brief, stage.run.run_id, g.id, g.derived_from) for g in gaps],
        int(reserve * APPROACH_SHARE),
    )
    for row, (kept, dropped) in zip(base["gaps"], approaches, strict=True):
        row["approaches"] = kept
        if dropped:
            row["approaches_omitted"] = dropped
    if stage.investigations:
        research = _children(stage.investigations, int(reserve * CHILD_SHARE))
        for row, value in zip(base["investigations"], research, strict=True):
            if value is not None:
                row["research"] = value
    used = len(canonical([g["approaches"] for g in base["gaps"]])) + len(
        canonical([i.get("research") for i in base.get("investigations", [])])
    )
    searched, left_out = _searched(
        criterion_history(history, brief, stage.run.run_id, open_criteria, shown_ids),
        max(reserve - used, 0),
    )
    for row in base["criteria"]:
        cid = row["id"]
        if cid in searched:
            row["searched"] = searched[cid]
        if left_out.get(cid):
            row["searched_omitted"] = left_out[cid]
    # Then unread links; the discovery statistics take what is left.
    request, links = with_links(
        base, unread, min(limit, len(canonical(base)) + limit // LINK_SHARE)
    )
    room = min(BACKGROUND_CHARS, limit - len(canonical(request)) - MARGIN)
    request["background"] = {
        **request["background"],
        "discovery": discovery_details(summary, room),
    }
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


def _searched(
    by_criterion: Mapping[str, list[str]], budget: int
) -> tuple[dict[str, list[str]], dict[str, int]]:
    """The newest earlier searches of each criterion, taken in turn across criteria,
    within ``budget`` characters; an older search is left out before a newer one.
    Returns them and, per criterion, how many were left out."""
    kept: dict[str, list[str]] = {c: [] for c in by_criterion}
    used = 0
    for rank in range(max((len(v) for v in by_criterion.values()), default=0)):
        for criterion, lines in by_criterion.items():
            if rank < len(lines) and used + len(lines[rank]) + 3 <= budget:
                kept[criterion].append(lines[rank])
                used += len(lines[rank]) + 3
    omitted = {c: len(v) - len(kept[c]) for c, v in by_criterion.items() if len(v) > len(kept[c])}
    return {c: v for c, v in kept.items() if v}, omitted


def _fit_approaches(
    rows: list[list[dict[str, Any]]], budget: int
) -> list[tuple[list[dict[str, Any]], int]]:
    """Each gap's approaches, bounded: the newest ``APPROACH_SEARCHES`` searches per
    approach, at most ``GAP_HISTORY_CHARS`` per gap, and all gaps within ``budget``
    (the gap with the longest history shrinks first). A gap shrinks by its oldest
    search (keeping one per approach), then by whole approaches, productive ones
    before unproductive ones, so unsuccessful approaches stay visible longest.
    Returns, per gap, its approaches and how many approaches were left out."""
    gaps: list[tuple[list[dict[str, Any]], list[int]]] = []
    for approaches in rows:
        kept = []
        for row in approaches:
            searches = list(row["searches"])
            row = {**row, "searches": searches[-APPROACH_SEARCHES:]}
            if len(searches) > APPROACH_SEARCHES:
                row["searches_omitted"] = len(searches) - APPROACH_SEARCHES
            kept.append(row)
        gaps.append((kept, [0]))

    def size(kept: list[dict[str, Any]]) -> int:
        return len(canonical(kept))

    def shrink(kept: list[dict[str, Any]], dropped: list[int]) -> bool:
        widest = max(kept, key=lambda r: len(r["searches"]), default=None)
        if widest is not None and len(widest["searches"]) > 1:
            widest["searches"].pop(0)
            widest["searches_omitted"] = widest.get("searches_omitted", 0) + 1
            return True
        if not kept:
            return False
        productive = [i for i, r in enumerate(kept) if r.get("evidence")]
        kept.pop(productive[0] if productive else 0)
        dropped[0] += 1
        return True

    for kept, dropped in gaps:
        while size(kept) > GAP_HISTORY_CHARS and shrink(kept, dropped):
            pass
    while sum(size(k) for k, _ in gaps) > budget:
        kept, dropped = max(gaps, key=lambda g: size(g[0]))
        if not shrink(kept, dropped):
            break
    return [(kept, dropped[0]) for kept, dropped in gaps]


def _children(
    investigations: tuple[Mapping[str, Any], ...], budget: int
) -> list[dict[str, Any] | None]:
    """Each child investigation's research (None if it has not run), the children
    that ran sharing ``budget`` characters equally (``programme.trim_research``)."""
    ran = [i for i in investigations if "research" in i]
    share = budget // max(len(ran), 1)
    return [
        trim_research(i["research"], share) if "research" in i else None for i in investigations
    ]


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


async def essentials(stage: Stage, discovery: Mapping[str, Any]) -> dict[str, Any]:
    """The background the planner always receives: a follow-up's parent findings,
    pending work, and the source scope and permissions from the discovery summary."""
    brief = stage.brief
    knowledge = Knowledge(stage.corpus.db)
    parent = await _parent_findings(knowledge, stage)
    return {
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
        "discovery": {k: discovery[k] for k in SOURCE_KEYS if k in discovery},
    }


SOURCE_KEYS = ("open_web", "source_scope", "reviewed_publishers", "denied_hosts")


def discovery_details(discovery: Mapping[str, Any], room: int) -> dict[str, Any]:
    """The source scope and permissions, with the discovery statistics fitted to
    ``room`` characters (``outcomes.fit``). Earlier executions' searches are not
    repeated here: the relevant ones are listed under the gaps, the criteria and the
    children."""
    sources = {k: discovery[k] for k in SOURCE_KEYS if k in discovery}
    searches = discovery.get("searches", [])
    details = {k: v for k, v in discovery.items() if k not in SOURCE_KEYS}
    details["searches"] = [e for e in searches if not e.get("earlier_run")]
    earlier = len(searches) - len(details["searches"])
    if room < 1_000:
        value: dict[str, Any] = {**sources, "statistics": "omitted: no room in this request"}
    else:
        value = {**sources, **fit(details, room)}
    if earlier:
        value["earlier_searches_listed_elsewhere"] = earlier
    return value


async def background(stage: Stage, limit: int = BACKGROUND_CHARS) -> dict[str, Any]:
    """The planner's background: the essentials always, the discovery statistics
    within what is left of ``limit`` characters."""
    discovery = await Knowledge(stage.corpus.db).discovery(stage.brief, stage.run.run_id)
    value = await essentials(stage, discovery)
    room = limit - len(canonical({"background": value}))
    return {**value, "discovery": discovery_details(discovery, room)}


def _now() -> str:
    return datetime.now(UTC).isoformat()
