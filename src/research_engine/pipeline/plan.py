"""Initial discovery queries from the planner (plan §4.4, round 0).

The planner only adds to the required-language queries generated in code, so
an unusable planner reply degrades to those queries instead of ending the run.

When the project already has an assessment (a continuation run), the request
also carries ``continuation``: each criterion's state, what is established and
its gaps, pending work, and the discovery summary with every earlier search and
site outcome, bounded to ``CONTINUATION_CHARS`` and to the room the planner's
context leaves. The planner then plans for the
gaps from what is known instead of starting from the question alone.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.follow import pending_count
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.outcomes import fit
from research_engine.pipeline.schemas import PlannedQuery, QueryPlan
from research_engine.pipeline.stage import Stage


async def plan(stage: Stage) -> list[Query]:
    brief = stage.brief
    known = {c.criterion_id for c in brief.criteria}
    languages = set(brief.required_languages)
    request: dict[str, Any] = {
        "question": brief.question,
        "criteria": [{"id": c.criterion_id, "text": c.text} for c in brief.criteria],
        "required_languages": list(brief.required_languages),
        "jurisdiction": brief.jurisdiction,
        "refs": {},
    }
    room = stage.caller.profiles["planner"].max_context_chars - len(canonical(request)) - 100
    previous = await continuation(stage, min(CONTINUATION_CHARS, room))
    if previous is not None:
        request["continuation"] = previous
    try:
        result = await stage.caller.call(
            "planner", request, QueryPlan, _validator(known, languages)
        )
    except ModelOutputInvalid:
        return []
    return [to_query(q, known) for q in result.value.queries if usable(q, known, languages)]


def to_query(planned: PlannedQuery, known: set[str]) -> Query:
    ids = tuple(dict.fromkeys(i for i in planned.criterion_ids if i in known))
    intent = (planned.intent or "").strip() or None
    return Query(planned.text.strip(), planned.language.strip().lower(), ids, intent)


def usable(planned: PlannedQuery, known: set[str], languages: set[str]) -> bool:
    """Text, a known criterion, and one of the brief's language codes (any code
    when the brief requires none); the search provider rejects other values."""
    language = planned.language.strip().lower()
    return (
        bool(planned.text.strip())
        and any(i in known for i in planned.criterion_ids)
        and (language in languages if languages else len(language) == 2)
    )


def _validator(known: set[str], languages: set[str]) -> Callable[[QueryPlan], Validation]:
    def validate(value: QueryPlan) -> Validation:
        rejected = tuple(q.text for q in value.queries if not usable(q, known, languages))
        return Validation(accepted=len(value.queries) - len(rejected), rejected=rejected)

    return validate


CONTINUATION_CHARS = 14_000
ANSWER_CHARS, GAP_CHARS, GAPS = 300, 200, 3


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


async def continuation(stage: Stage, limit: int = CONTINUATION_CHARS) -> dict[str, Any] | None:
    """What earlier runs of the project established and left open, within ``limit``
    characters, or None (no earlier assessment, or no room)."""
    brief = stage.brief
    knowledge = Knowledge(stage.corpus.db)
    latest = await knowledge.latest_assessment(brief)
    parent = await _parent_findings(knowledge, stage)
    if latest is None and not parent:
        return None
    criteria = []
    for criterion in brief.criteria if latest else ():
        assert latest is not None
        state = latest.states.get(criterion.criterion_id)
        if state is None:
            continue
        criteria.append(
            {
                "id": criterion.criterion_id,
                "state": state.status.value,
                "established": state.answer[:ANSWER_CHARS],
                "gaps": [gap[:GAP_CHARS] for gap in state.gaps[:GAPS]],
            }
        )
    value: dict[str, Any] = {
        "criteria": criteria,
        **({"parent_findings": parent} if parent else {}),
        "pending": {
            "selected_links": await pending_count(stage),
            "passages_not_extracted": len(
                await stage.corpus.unextracted(brief, stage.excluded_documents)
            ),
            "evidence_not_verified": await knowledge.unverified_links(
                brief.project_id, stage.scope_keys
            ),
        },
    }
    while parent and len(canonical({"continuation": value})) > limit:
        parent.pop()  # the parent background shrinks first
    room = limit - len(canonical({"continuation": value}))
    if room < 1_000:
        return None if len(canonical({"continuation": value})) > limit else value
    value["discovery"] = fit(await knowledge.discovery(brief), room)
    return value
