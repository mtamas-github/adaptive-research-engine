"""Initial discovery queries from the planner (plan §4.4, round 0).

The planner only adds to the required-language queries generated in code, so
an unusable planner reply degrades to those queries instead of ending the run.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from research_engine.pipeline.caller import Validation
from research_engine.pipeline.discovery import Query
from research_engine.pipeline.errors import ModelOutputInvalid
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
    try:
        result = await stage.caller.call(
            "planner", request, QueryPlan, _validator(known, languages)
        )
    except ModelOutputInvalid:
        return []
    return [to_query(q, known) for q in result.value.queries if usable(q, known, languages)]


def to_query(planned: PlannedQuery, known: set[str]) -> Query:
    ids = tuple(dict.fromkeys(i for i in planned.criterion_ids if i in known))
    return Query(planned.text.strip(), planned.language.strip().lower(), ids)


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
