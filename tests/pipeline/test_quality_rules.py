"""Research-quality rules that need no database: query order across criteria,
refused site: queries, writer sections and qualifications, claim context."""

from __future__ import annotations

import uuid
from decimal import Decimal

from research_engine.agents.answers import ResearchNarrative
from research_engine.pipeline.brief import Brief, Criterion, Limits, SourcePolicy, SourceRule
from research_engine.pipeline.discovery import Query, _unreviewed_site, order_queries
from research_engine.pipeline.knowledge import EvidenceItem
from research_engine.pipeline.outcome import CriterionStatus
from research_engine.pipeline.write import Facts, _request, labelled, render, sections_from

BRIEF = Brief(
    project_id=uuid.uuid4(),
    question="Which loans exist?",
    criteria=tuple(Criterion(f"c{i}", f"Criterion {i}") for i in range(1, 5)),
    required_languages=("hu", "en"),
    jurisdiction="Hungary",
    source_policy=SourcePolicy(
        permitted_hosts=frozenset(),
        rules=(SourceRule(domain="gazette.example.hu", path_prefixes=("/docs/",)),),
    ),
    limits=Limits(max_usd=Decimal("1"), max_active_seconds=60),
)


def q(text: str, criterion: str, language: str = "hu") -> Query:
    return Query(text, language, (criterion,))


def test_open_criteria_go_first_and_later_criteria_are_not_starved():
    queries = [q(f"{c}-{n}", c) for c in ("c1", "c2", "c3", "c4") for n in (1, 2, 3)]
    states = {"c1": CriterionStatus.PARTIAL, "c2": CriterionStatus.PARTIAL}

    ordered = [x.text for x in order_queries(BRIEF, queries, states)]

    # Unanswered c3 and c4 lead; every criterion has one before any has a second.
    assert ordered[:4] == ["c3-1", "c4-1", "c1-1", "c2-1"]
    assert ordered[4:8] == ["c3-2", "c4-2", "c1-2", "c2-2"]


def test_language_is_preferred_not_forced():
    queries = [q("a", "c1", "hu"), q("b", "c1", "hu"), q("c", "c1", "en"), q("d", "c2", "hu")]

    ordered = [x.text for x in order_queries(BRIEF, queries, {})]

    # c1 starts with hu; c2 has only hu, so it is still taken; c1 then prefers en.
    assert ordered == ["a", "d", "c", "b"]
    only_hu = [q("x", "c1", "hu"), q("y", "c1", "hu")]
    assert [x.text for x in order_queries(BRIEF, only_hu, {})] == ["x", "y"]


def test_site_queries_for_unreviewed_hosts_are_dropped():
    assert _unreviewed_site(BRIEF, q("site:bank.example.hu hitel", "c1"))
    assert not _unreviewed_site(BRIEF, q("site:gazette.example.hu hitel", "c1"))
    assert not _unreviewed_site(BRIEF, q("hitel kamat", "c1"))


def item(claim: str, period: str | None = None, units: str | None = None) -> EvidenceItem:
    return EvidenceItem(
        uuid.uuid4(),
        claim,
        "supporting",
        ("c1",),
        uuid.uuid4(),
        f"https://x/{claim}",
        "T",
        period,
        units,
    )


def test_writer_request_carries_claim_dates_units_and_reference_date():
    entries = [(item("Deadline", "until 2026-12-31", None),), (item("Rate", None, "%"),)]

    request = _request(BRIEF, entries, [], "2026-12-04")

    assert request["reference_date"] == "2026-12-04"
    assert request["evidence"][0]["time_period"] == "until 2026-12-31"
    assert "units" not in request["evidence"][0]
    assert request["evidence"][1]["units"] == "%"


def test_writer_sections_and_qualifications_survive_with_their_bindings():
    entries = [(item("Window to 31 December 2026", "2026"),), (item("2001 scheme", "2001"),)]
    value = ResearchNarrative.model_validate(
        {
            "sections": [
                {
                    "title": "MFB Élelmiszeripari Forgóeszköz Hitelprogram 2025",
                    "requirement_ids": ["c1"],
                    "statements": [
                        {
                            "text": "Contracts may be concluded until 31 December 2026.",
                            "evidence_ids": ["E1"],
                            "classification": "verified_fact",
                            "qualifications": ["Current availability is not established."],
                        },
                        {
                            "text": "An invented rate of 3% applies.",
                            "evidence_ids": ["E9"],
                            "classification": "verified_fact",
                            "qualifications": [],
                        },
                    ],
                },
                {
                    "title": "Historical schemes",
                    "requirement_ids": ["c1"],
                    "statements": [
                        {
                            "text": "A 2001 decree supported investment loans.",
                            "evidence_ids": ["E2"],
                            "classification": "verified_fact",
                            "qualifications": ["Historical: the scheme ended in 2002."],
                        }
                    ],
                },
            ]
        }
    )

    sections, rejected = sections_from(value, labelled(entries))
    facts = Facts("max_rounds", {}, [], {}, 0, 0)
    markdown = render(BRIEF, sections, facts)

    assert rejected == 1  # the statement citing an unknown label is not published
    assert "invented rate" not in markdown
    assert "### MFB Élelmiszeripari Forgóeszköz Hitelprogram 2025" in markdown
    assert "### Historical schemes" in markdown
    assert "- Contracts may be concluded until 31 December 2026. [1]" in markdown
    assert "  - Current availability is not established." in markdown
    assert "  - Historical: the scheme ended in 2002." in markdown
