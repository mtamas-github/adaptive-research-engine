"""Report rendering is pure: criteria show status and gaps, and the report says when
the source policy, not the stop reason, bounded the research. No database."""

from __future__ import annotations

import uuid
from decimal import Decimal

from research_engine.pipeline.brief import Brief, Criterion, Limits, SourcePolicy
from research_engine.pipeline.outcome import CriterionState, CriterionStatus
from research_engine.pipeline.policy import PATH_NOT_GRANTED, UNREVIEWED
from research_engine.pipeline.write import Facts, render

BRIEF = Brief(
    project_id=uuid.uuid4(),
    question="Which loans exist?",
    criteria=(Criterion("c1", "Name the loans"),),
    required_languages=("en",),
    jurisdiction=None,
    source_policy=SourcePolicy(permitted_hosts=frozenset()),
    limits=Limits(max_usd=Decimal("1"), max_active_seconds=60),
)


def facts(denials: dict[str, str], retained: int) -> Facts:
    state = CriterionState(
        "c1",
        CriterionStatus.PARTIAL,
        "Answer text that cites E3 and may disagree with the findings",
        gaps=("Interest rates are not established",),
    )
    return Facts(
        stop="max_rounds",
        criteria={"c1": state},
        searched=[],
        denials=denials,
        unprocessed_passages=0,
        unverified_links=0,
        retained_documents=retained,
    )


def test_criteria_show_status_and_gaps_not_the_assessor_answer():
    markdown = render(BRIEF, [], facts({}, 0))
    assert "| Name the loans | partial | Interest rates are not established |" in markdown
    assert "E3" not in markdown and "Answer text" not in markdown


def test_policy_limit_is_stated_when_refusals_outnumber_retained_documents():
    denials = {
        "https://a.example/1": f"a.example {UNREVIEWED}",
        "https://b.example/2": f"b.example {UNREVIEWED}",
        "https://c.example/x": f"c.example {PATH_NOT_GRANTED}",
    }
    limited = render(BRIEF, [], facts(denials, 1))
    assert "Source permissions limited this research" in limited
    assert "3 search results were refused (2 from publishers not reviewed, 1 outside" in limited
    assert "Source permissions limited" not in render(BRIEF, [], facts(denials, 5))


def test_gaps_citing_request_labels_are_dropped():
    from research_engine.pipeline.assess import _state
    from research_engine.pipeline.knowledge import EvidenceItem
    from research_engine.pipeline.schemas import CriterionAssessment

    item = EvidenceItem(
        uuid.uuid4(), "Loan A exists", "supporting", ("c1",), uuid.uuid4(), "u", "t"
    )
    row = CriterionAssessment(
        criterion_id="c1",
        state="partial",
        answer="Loan A exists",
        evidence_refs=["E1"],
        gaps=[
            {"text": "E1 gives no rate"},
            {"text": "Interest rates are not established"},
            {"text": "Route E75 detail"},
        ],
    )

    state = _state(row, {"E1": [item]})

    assert state.gaps == ("Interest rates are not established", "Route E75 detail")
