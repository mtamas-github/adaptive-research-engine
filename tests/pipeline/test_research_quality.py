"""Research-quality corrections: collective verification, assessment selection,
report consolidation and source titles.

Integration tests use a real database; only the model, search and fetch boundaries
are fakes. The scripted extractor, verifier and writer follow their prompt rules
mechanically so the plumbing can be checked. They are not evidence of how a live
model will judge, write or consolidate.
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from pipeline_fakes import FakeWeb, Page, ScriptedModel
from pipeline_harness import PERMITTED, Harness
from sqlalchemy import select, update
from test_stages import stage

from research_engine.agents.answers import ResearchNarrative
from research_engine.agents.evidence import (
    EvidenceVerdict,
    ExtractionChoices,
    SetVerdict,
    VerificationChoices,
)
from research_engine.db.models import AcquisitionDocument, Evidence, Source, SourcePassage
from research_engine.db.session import Database
from research_engine.pipeline.assess import assessment_request, fill, select_evidence
from research_engine.pipeline.caller import canonical
from research_engine.pipeline.corpus import LinkRow, digest
from research_engine.pipeline.discovery import Candidate, Query
from research_engine.pipeline.extract import extract
from research_engine.pipeline.knowledge import EvidenceItem, Knowledge
from research_engine.pipeline.retain import retain
from research_engine.pipeline.schemas import ConsolidatedReport
from research_engine.pipeline.verify import (
    INCOMPLETE_SET,
    MAX_SET,
    _complete_sets,
    decide,
    partial_views,
    units,
    verify,
)
from research_engine.pipeline.write import (
    Facts,
    Line,
    _Statement,
    bind_consolidation,
    source_conflict,
    source_titles,
    write,
)

BUDGET = f"https://{PERMITTED}/budget"
QUERY = Query("budget", "en", ("c1",))
YEAR_ROW = re.compile(r"^(\d{4}) \|", re.M)


def budget_html(extra: str = "", first: int = 1800) -> str:
    """A municipal budget table long enough to continue across several passages."""
    rows = "".join(
        f"<tr><th>{y}</th><td>{y % 97 * 11}</td><td>{y % 89 * 13}</td><td>{y % 83}</td></tr>"
        for y in range(first, 2026)
    )
    return (
        "<html><head><meta charset='utf-8'><title>Városi költségvetés</title></head><body>"
        "<h1>Városi költségvetés [millió forint]</h1>"
        "<table><thead><tr><th>Év</th><th>Bevétel</th><th>Kiadás</th><th>Hiány</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>{extra}</body></html>"
    )


def budget_web(html: str | None = None) -> FakeWeb:
    return FakeWeb(
        pages={BUDGET: Page(html or budget_html())},
        results_by_language={"en": [BUDGET], "hu": [BUDGET]},
    )


def whole_series(first: int, last: int):  # type: ignore[no-untyped-def]
    """One claim about the whole table, citing every passage that holds its rows."""

    def handler(request: dict[str, Any]) -> ExtractionChoices:
        ids = [c["id"] for c in request["criteria"]]
        cited = [p["ref"] for p in request["passages"] if YEAR_ROW.search(p["text"])]
        return ExtractionChoices.model_validate(
            {
                "claims": [
                    {
                        "text": f"Annual budget figures are given for every year {first}–{last}.",
                        "kind": "direct",
                        "requirement_ids": ids[:1],
                        "applicable_jurisdictions": [],
                        "legal_origin": None,
                        "time_period": f"{first}–{last}",
                        "units": "millió forint",
                        "denominator": None,
                        "references": [{"passage_id": r, "stance": "supporting"} for r in cited],
                    }
                ],
                "passages": [
                    {
                        "passage_id": p["ref"],
                        "languages": ["hu"],
                        "material": True,
                        "status": "complete",
                        "rationale": "Fixture",
                    }
                    for p in request["passages"]
                ],
                "overflow": False,
                "unresolved_questions": [],
            }
        )

    return handler


def verify_series(request: dict[str, Any]) -> VerificationChoices:
    """Each passage judged alone; each set judged on the union of its passages."""

    def span(claim: str) -> tuple[int, int]:
        first, last = re.findall(r"(\d{4})", claim)[:2]
        return int(first), int(last)

    def years(text: str) -> set[int]:
        return {int(y) for y in YEAR_ROW.findall(text)}

    links = {link["ref"]: link for link in request["links"]}
    verdicts = []
    for link in request["links"]:
        first, last = span(link["claim"])
        own = years(link["passage"])
        needed = set(range(first, last + 1))
        support = (
            "independent" if needed <= own else ("collective" if own & needed else "insufficient")
        )
        verdicts.append(
            {
                "supported": support == "independent",
                "jurisdiction_matches": True,
                "scope_matches": True,
                "time_matches": True,
                "original_source": True,
                "rationale": f"Rows {min(own, default=0)}–{max(own, default=0)}",
                "evidence_id": link["ref"],
                "applicable_jurisdictions": [],
                "context_refs": [],
                "support": support,
            }
        )
    sets = []
    for entry in request.get("sets", []):
        first, last = span(entry["claim"])
        needed = set(range(first, last + 1))
        holding = [e for e in entry["links"] if years(links[e]["passage"]) & needed]
        union = set().union(*(years(links[e]["passage"]) for e in entry["links"]))
        sets.append(
            {
                "set_id": entry["ref"],
                "supported": needed <= union,
                "jurisdiction_matches": True,
                "scope_matches": True,
                "time_matches": True,
                "evidence_ids": holding,
                "rationale": "Union of the set's rows",
            }
        )
    return VerificationChoices.model_validate({"verdicts": verdicts, "sets": sets})


async def links_of(harness: Harness) -> list[tuple[Evidence, SourcePassage]]:
    async with harness.database.transaction() as session:
        return [
            (e, p)
            for e, p in (
                await session.execute(
                    select(Evidence, SourcePassage)
                    .join(SourcePassage, SourcePassage.id == Evidence.passage_id)
                    .where(Evidence.project_id == harness.project.id)
                    .order_by(SourcePassage.start_offset)
                )
            ).all()
        ]


def link(claim: Any = None, document: Any = None, stance: str = "supporting", start: int = 0):  # type: ignore[no-untyped-def]
    return LinkRow(
        evidence_id=uuid.uuid4(),
        claim="claim",
        stance=stance,
        passage="text",
        passage_id=uuid.uuid4(),
        claim_id=claim,
        document_id=document,
        start=start,
    )


def verdict(ref: str, support: str | None, supported: bool = False) -> EvidenceVerdict:
    return EvidenceVerdict(
        supported=supported,
        jurisdiction_matches=True,
        scope_matches=True,
        time_matches=True,
        original_source=True,
        rationale="unit",
        evidence_id=ref,
        applicable_jurisdictions=[],
        support=support,  # type: ignore[arg-type]
    )


def set_verdict(needed: list[str], supported: bool = True) -> SetVerdict:
    return SetVerdict(
        set_id="S1",
        supported=supported,
        jurisdiction_matches=True,
        scope_matches=True,
        time_matches=True,
        evidence_ids=needed,
        rationale="unit",
    )


def item(claim: str, document: uuid.UUID | None = None, **kw: Any) -> EvidenceItem:
    values: dict[str, Any] = {
        "evidence_id": uuid.uuid4(),
        "claim": claim,
        "stance": "supporting",
        "criterion_ids": ("c1",),
        "document_id": document or uuid.uuid4(),
        "url": "https://example.test/doc",
        "title": "Doc",
    }
    return EvidenceItem(**{**values, **kw})


# --------------------------------------------------------------------------- evidence sets


def test_a_claims_links_on_one_version_form_a_bounded_set():
    claim, version, other_version = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    same = [link(claim, version, start=s) for s in (4800, 0, 2400)]
    elsewhere = link(claim, other_version)  # another document: never combined
    opposing = link(claim, version, stance="opposing")
    lone = link(uuid.uuid4(), version)
    grouped = units([*same, elsewhere, opposing, lone])

    assert [len(u) for u in grouped] == [3, 1, 1, 1]
    assert [lk.start for lk in grouped[0]] == [0, 2400, 4800]  # passage order
    many = units([link(claim, version, start=i) for i in range(MAX_SET + 2)])
    assert [len(u) for u in many] == [MAX_SET, 2]


def test_support_classes_decide_the_link():
    together = set_verdict(["E1", "E2"])
    assert decide("E1", verdict("E1", "independent", supported=True), None) == (True, "independent")
    assert decide("E1", verdict("E1", "collective"), together) == (True, "collective")
    assert decide("E1", verdict("E1", "partial"), together) == (True, "collective")
    assert decide("E1", verdict("E1", "partial"), None) == (False, "partial")
    assert decide("E1", verdict("E1", "contradicts"), together) == (False, "contradicts")
    assert decide("E3", verdict("E3", "collective"), together) == (False, "partial")  # not needed
    assert decide("E1", verdict("E1", "collective"), set_verdict(["E1"], False)) == (
        False,
        "partial",
    )
    assert decide("E1", verdict("E1", "insufficient"), None) == (False, "insufficient")
    # Verdicts made before evidence sets existed keep their meaning.
    assert decide("E1", verdict("E1", None, supported=True), None) == (True, "independent")


def test_collective_support_needs_every_needed_link():
    outcomes = {"E1": (True, "collective"), "E2": (False, "contradicts")}
    assert _complete_sets(outcomes, {"S1": set_verdict(["E1", "E2"])}) == {
        "E1": (False, "set_incomplete"),
        "E2": (False, "contradicts"),
    }
    unanswered = {"E1": (True, "collective")}  # E2 had no verdict
    assert _complete_sets(unanswered, {"S1": set_verdict(["E1", "E2"])})["E1"][0] is False
    complete = {"E1": (True, "collective"), "E2": (True, "collective")}
    assert _complete_sets(complete, {"S1": set_verdict(["E1", "E2"])}) == complete


@pytest.mark.integration
async def test_a_whole_table_claim_is_verified_collectively(harness):
    model = ScriptedModel({"extractor": whole_series(1800, 2025), "verifier": verify_series})
    s = await stage(harness, budget_web(), model)
    await retain(s, [Candidate(BUDGET, "Budget", QUERY)])
    await extract(s)
    before = {p.id: (p.text, p.content_hash) for _, p in await links_of(harness)}

    summary = await verify(s)

    rows = await links_of(harness)
    assert len(rows) >= 3 and summary.verified == len(rows) == summary.collective
    request = next(r for role, r in model.calls if role == "verifier")
    [offered] = request["sets"]
    assert offered["links"] == [link["ref"] for link in request["links"]]
    passage_ids = [str(p.id) for _, p in rows]
    for evidence, passage in rows:
        detail = evidence.provenance["verdict"]
        assert evidence.verification_status == "verified"
        assert detail["support_basis"] == "collective" and detail["support"] == "collective"
        assert detail["evidence_set"]["passages"] == passage_ids
        assert set(detail["evidence_set"]["needed"]) == {str(e.id) for e, _ in rows}
        assert evidence.excerpt == passage.text  # the original passage, not a concatenation
        assert before[passage.id] == (passage.text, passage.content_hash)
        assert digest(passage.text or "") == passage.content_hash

    knowledge = Knowledge(harness.database)
    assert len(await knowledge.evidence(s.brief)) == len(rows)
    # A needed link that is later withdrawn withdraws its set-mates' collective support.
    async with harness.database.transaction() as session:
        await session.execute(
            update(Evidence)
            .where(Evidence.id == rows[0][0].id)
            .values(verification_status="rejected")
        )
    assert await knowledge.evidence(s.brief) == []


@pytest.mark.integration
async def test_a_claim_beyond_what_its_passages_hold_is_rejected(harness):
    """The table ends in 2025; a claim to 2030 is genuinely unsupported."""
    model = ScriptedModel({"extractor": whole_series(1800, 2030), "verifier": verify_series})
    s = await stage(harness, budget_web(), model)
    await retain(s, [Candidate(BUDGET, "Budget", QUERY)])
    await extract(s)

    summary = await verify(s)

    rows = await links_of(harness)
    assert summary.verified == 0 and summary.rejected == len(rows) >= 3
    for evidence, _ in rows:
        detail = evidence.provenance["verdict"]
        assert evidence.verification_status == "rejected"
        assert detail["support_basis"] == "partial"
        assert detail["evidence_set"]["supported"] is False


def test_claims_beyond_the_set_limit_are_partial_views():
    claim, version = uuid.uuid4(), uuid.uuid4()
    big = [link(claim, version, start=i) for i in range(MAX_SET + 1)]
    small = [link(uuid.uuid4(), version, start=i) for i in range(MAX_SET)]
    assert partial_views([*big, *small]) == {lk.evidence_id for lk in big}


@pytest.mark.integration
async def test_an_evidence_set_beyond_the_limit_is_not_rejected_as_unsupported(harness):
    """Seven passages: no set shows all of them, so the claim is not judged false."""
    model = ScriptedModel({"extractor": whole_series(1000, 2025), "verifier": verify_series})
    s = await stage(harness, budget_web(budget_html(first=1000)), model, max_output_tokens=16_000)
    await retain(s, [Candidate(BUDGET, "Budget", QUERY)])
    await extract(s)

    summary = await verify(s)

    rows = await links_of(harness)
    assert len(rows) > MAX_SET
    assert summary.rejected == 0 and summary.unverifiable == len(rows)
    for evidence, _ in rows:
        assert evidence.verification_status == "unverifiable"
        assert evidence.provenance["verdict"]["unverifiable"] == INCOMPLETE_SET
    assert await Knowledge(harness.database).evidence(s.brief) == []


# --------------------------------------------------------------------------- assessment


def test_assessment_fills_the_request_instead_of_a_fixed_cap():
    document = uuid.uuid4()
    early = [item(f"Early general statement {i} " + "x" * 80, document) for i in range(30)]
    late = item("The yield table is in kg/hectare and runs from 1990 to 2026.", document)
    evidence = [*early, late]  # oldest first, as Knowledge returns it
    criteria = ["c1"]

    assert late in select_evidence(evidence, "c1")  # newest first within a document
    minimum = select_evidence(evidence, "c1")
    assert len(minimum) == 12

    def size(picked: list[EvidenceItem]) -> int:
        return sum(len(e.claim) + 40 for e in picked)

    budget = size(minimum) + 5 * 150
    filled = fill(evidence, criteria, size, budget)
    assert len(filled) > len(minimum) and size(filled) <= budget
    assert set(fill(evidence, criteria, size, 10**9)) == set(evidence)  # bounded only by size


def test_assessment_request_says_how_much_evidence_was_left_out():
    from research_engine.pipeline.brief import Criterion

    evidence = [item(f"Claim {i}") for i in range(5)]
    criterion = Criterion("c1", "Criterion text")
    brief = type("B", (), {"required_languages": ("en",)})()
    request = assessment_request(brief, [criterion], evidence[:2], evidence, None)  # type: ignore[arg-type]
    assert request["criteria"][0]["omitted"] == 3
    assert len(request["evidence"]) == 2


# --------------------------------------------------------------------------- consolidation


def statements(*specs: tuple[str, str, str]) -> dict[str, _Statement]:
    out = {}
    for n, (section, text, classification) in enumerate(specs, 1):
        # A conflict statement cites two sources (two document versions).
        cited = [item(text)] + (
            [item(text + " (other source)")] if classification == "contradictory" else []
        )
        out[f"S{n}"] = _Statement(
            f"S{n}", section, Line(text, cited, (f"limit of S{n}",), classification), classification
        )
    return out


def test_only_conflicting_sources_are_protected_from_being_superseded():
    one_document = uuid.uuid4()

    def statement(cited: list[EvidenceItem], classification: str = "contradictory") -> _Statement:
        return _Statement("S1", "Subject", Line("text", cited), classification)

    framed = statement([item("a", one_document), item("b", one_document)])
    opposing = statement([item("a", one_document), item("b", one_document, stance="opposing")])
    two_sources = statement([item("a"), item("b")])
    assert not source_conflict(framed)  # a writer's label on one source's evidence
    assert source_conflict(opposing) and source_conflict(two_sources)
    assert not source_conflict(statement([item("a"), item("b")], "verified_fact"))

    by_ref = {
        "S1": _Statement(
            "S1", "A", Line("A conflict of sources.", two_sources.line.cited), "contradictory"
        ),
        "S2": _Statement(
            "S2", "A", Line("Framed as conflict.", framed.line.cited), "contradictory"
        ),
        "S3": _Statement("S3", "A", Line("Replacement.", [item("c")]), "verified_fact"),
    }
    value = ConsolidatedReport.model_validate(
        {
            "answer": [],
            "sections": [{"title": "A", "items": [{"statement_ids": ["S3"]}]}],
            "tables": [],
            "dropped": [
                {"statement_id": "S1", "reason": "superseded", "by": ["S3"]},
                {"statement_id": "S2", "reason": "superseded", "by": ["S3"]},
            ],
        }
    )
    texts = [line.text for s in bind_consolidation(value, by_ref).sections for line in s.lines]
    assert "A conflict of sources." in texts and "Framed as conflict." not in texts


def test_consolidation_merges_drops_superseded_and_reinstates_the_rest():
    by_ref = statements(
        ("Budget A", "No budget dataset was identified.", "verified_fact"),  # S1
        ("Budget B", "The city budget table covers 1800–2025.", "verified_fact"),  # S2
        ("Budget B", "Two sources give different 1900 deficits.", "contradictory"),  # S3
        ("Limits", "Units are not stated for 1800.", "verified_fact"),  # S4
        ("Limits", "Units are not stated for 1801.", "verified_fact"),  # S5
        ("Other", "Forgotten finding.", "verified_fact"),  # S6
    )
    value = ConsolidatedReport.model_validate(
        {
            "answer": [
                {"statement_ids": ["S2"], "text": "The city budget table covers 1800–2025."}
            ],
            "sections": [
                {"title": "Budget", "items": [{"statement_ids": ["S2"]}]},
                {
                    "title": "Limits",
                    "items": [
                        {
                            "statement_ids": ["S4", "S5"],
                            "text": "Units are not stated for 1800–1801.",
                        },
                        {"statement_ids": ["S99"]},
                    ],
                },
            ],
            "tables": [
                {
                    "title": "Products",
                    "columns": ["Product", "Period"],
                    "rows": [{"cells": ["Budget | table", "1800–2025"], "statement_ids": ["S2"]}],
                }
            ],
            "dropped": [
                {"statement_id": "S1", "reason": "superseded", "by": ["S2"]},
                {"statement_id": "S3", "reason": "duplicate", "by": ["S2"]},  # a conflict: kept
            ],
        }
    )

    narrative = bind_consolidation(value, by_ref)

    texts = [line.text for s in narrative.sections for line in s.lines]
    assert "No budget dataset was identified." not in texts  # superseded
    assert "Two sources give different 1900 deficits." in texts  # contradiction never dropped
    assert "Forgotten finding." in texts  # unaccounted: reinstated under its section
    assert "Units are not stated for 1800–1801." in texts
    merged = next(line for s in narrative.sections for line in s.lines if "1800–1801" in line.text)
    assert merged.qualifications == ("limit of S4", "limit of S5")
    assert {e.claim for e in merged.cited} == {by_ref["S4"].line.text, by_ref["S5"].line.text}
    assert narrative.rejected == 1  # the item naming S99
    assert [line.text for line in narrative.answer] == ["The city budget table covers 1800–2025."]
    assert narrative.tables[0].rows[0][1] == by_ref["S2"].line.cited
    titles = [s.title for s in narrative.sections]
    assert len(titles) == len(set(titles))


def consolidating_writer(request: dict[str, Any]) -> Any:
    """Writes one statement per evidence item (plus an absence conclusion in part 1);
    consolidates by subject, superseding the absence conclusion."""
    if "statements" in request:
        refs = {s["ref"]: s for s in request["statements"]}
        absence = [r for r, s in refs.items() if s["text"].startswith("No ")]
        kept = [r for r in refs if r not in absence]
        by_section: dict[str, list[str]] = {}
        for ref in kept:
            by_section.setdefault(refs[ref]["section"], []).append(ref)
        return ConsolidatedReport.model_validate(
            {
                "answer": [{"statement_ids": kept[:1], "text": "Direct answer from S1."}],
                "sections": [
                    {"title": title, "items": [{"statement_ids": ids}]}
                    for title, ids in by_section.items()
                ],
                "tables": [
                    {
                        "title": "Comparison",
                        "columns": ["Subject", "Detail"],
                        "rows": [{"cells": ["Budget", "1800–2025"], "statement_ids": kept[:1]}],
                    }
                ],
                "dropped": [
                    {"statement_id": r, "reason": "superseded", "by": kept[-1:]} for r in absence
                ],
            }
        )
    evidence = request["evidence"]
    statements = [
        {
            "text": f"Finding: {e['claim'][:60]}",
            "evidence_ids": [e["ref"]],
            "classification": "verified_fact",
            "qualifications": [],
        }
        for e in evidence
    ]
    if request.get("part", {}).get("number") == 1:
        statements.append(
            {
                "text": "No drought dataset was identified.",
                "evidence_ids": [evidence[0]["ref"]],
                "classification": "verified_fact",
                "qualifications": [],
            }
        )
    section = "Budget" if "budget" in evidence[0]["claim"] else "Drought"
    return ResearchNarrative.model_validate(
        {"sections": [{"title": section, "requirement_ids": ["c1"], "statements": statements}]}
    )


@pytest.mark.integration
async def test_a_split_report_is_consolidated_into_one(harness):
    model = ScriptedModel({"writer": consolidating_writer})
    s = await stage(harness, model=model, max_context_chars=20_000)
    budget = [
        item(f"Municipal budget claim {i}: " + "detail " * 120, url="https://a.test/budget")
        for i in range(8)
    ]
    drought = [
        item(f"Drought index claim {i}: " + "detail " * 120, url="https://b.test/drought")
        for i in range(8)
    ]
    facts = Facts("answered", {}, [], {}, 0, 0)

    report = await write(s, budget + drought, facts)

    writer_calls = [r for role, r in model.calls if role == "writer"]
    assert len(writer_calls) >= 3 and "statements" in writer_calls[-1]
    assert all("part" in r for r in writer_calls[:-1])
    assert "## Executive summary" in report.markdown and "Direct answer from S1." in report.markdown
    assert "No drought dataset was identified." not in report.markdown
    assert "| Subject | Detail | Sources |" in report.markdown
    headings = re.findall(r"^### (.+)$", report.markdown, re.M)
    assert len(headings) == len(set(headings))


# --------------------------------------------------------------------------- source titles


def test_a_damaged_title_never_replaces_a_decoded_one():
    url = "https://example.test/t"
    damaged = item("a", url=url, title="Fontosabb sz�nt�f�ldi")
    stripped = item("b", url=url, title="Fontosabb szntfldi")
    decoded = item("c", url=url, title="Fontosabb szántóföldi")
    assert source_titles([damaged, decoded])[url] == "Fontosabb szántóföldi"
    assert source_titles([decoded, stripped])[url] == "Fontosabb szántóföldi"


@pytest.mark.integration
async def test_old_version_evidence_takes_the_decoded_title_but_keeps_its_version(harness):
    model = ScriptedModel({"extractor": whole_series(1800, 2025), "verifier": verify_series})
    s = await stage(harness, budget_web(), model)
    await retain(s, [Candidate(BUDGET, "Vrosi kltsgvets", QUERY)])
    await extract(s)
    await verify(s)
    async with harness.database.transaction() as session:
        old = await session.scalar(
            select(AcquisitionDocument).where(AcquisitionDocument.project_id == harness.project.id)
        )
        assert old is not None
        old_id = old.id
        # As retained before titles were read from documents: search title only.
        old.provenance = {k: v for k, v in old.provenance.items() if k != "document_metadata"}
        await session.execute(
            update(Source).where(Source.id == old.source_id).values(title="Vrosi kltsgvets")
        )
    stale = await Knowledge(harness.database).evidence(s.brief)
    assert {e.title for e in stale} == {"Vrosi kltsgvets"}

    # A later version of the same source is read with its declared encoding.
    s2 = await stage(harness, budget_web(budget_html("<p>Frissítve</p>")))
    await retain(s2, [Candidate(BUDGET, "Vrosi kltsgvets", QUERY)])

    evidence = await Knowledge(harness.database).evidence(s.brief)
    assert evidence and {e.title for e in evidence} == {"Városi költségvetés"}
    assert {e.document_id for e in evidence} == {old_id}  # attribution unchanged


# --------------------------------------------------------------------------- retained M3


M3 = os.environ.get("ARE_M3_DATABASE_URL")
M3_PROJECT = uuid.UUID("89ce902f-1a43-452d-9697-2f4627027108")


@pytest.mark.skipif(not M3, reason="ARE_M3_DATABASE_URL not set (read-only M3 check)")
async def test_retained_m3_whole_series_claims_become_evidence_sets():
    """The rejected whole-series KSH claims would now be offered as one set each."""
    database = Database(M3 or "")
    try:
        async with database.transaction() as session:
            rows = (
                await session.execute(
                    select(
                        Evidence.id,
                        Evidence.claim_id,
                        Evidence.stance,
                        Evidence.verification_status,
                        Evidence.passage_id,
                        SourcePassage.acquisition_document_id,
                        SourcePassage.start_offset,
                        Source.canonical_url,
                    )
                    .join(SourcePassage, SourcePassage.id == Evidence.passage_id)
                    .join(Source, Source.id == Evidence.source_id)
                    .where(Evidence.project_id == M3_PROJECT, Source.canonical_url.like("%ksh.hu%"))
                )
            ).all()
    finally:
        await database.close()
    links = [LinkRow(r[0], "claim", r[2], "", r[4], "", r[1], r[5], r[6]) for r in rows]
    status = {r[0]: r[3] for r in rows}
    sets = [u for u in units(links) if len(u) > 1]
    all_rejected = [u for u in sets if all(status[lk.evidence_id] == "rejected" for lk in u)]
    assert all_rejected, "expected rejected multi-passage KSH claims to regroup"
    for unit in sets:
        assert len({lk.document_id for lk in unit}) == 1 and len(unit) <= MAX_SET
        assert [lk.start for lk in unit] == sorted(lk.start for lk in unit)


@pytest.mark.skipif(not M3, reason="ARE_M3_DATABASE_URL not set (read-only M3 check)")
async def test_retained_m3_assessment_sees_the_specific_findings():
    from research_engine.config import Settings, load_configuration
    from research_engine.pipeline.brief_file import load_brief

    config = load_configuration(Settings().config_dir, None)
    brief = load_brief(Path("config/acceptance/m3-continuation.yaml"), config).brief
    database = Database(M3 or "")
    try:
        knowledge = Knowledge(database)
        evidence = await knowledge.evidence(brief)
        discovery = await knowledge.discovery(brief)
    finally:
        await database.close()
    limit = 60_000
    budget = limit - min(len(canonical({"discovery": discovery})), limit // 4)
    group = list(brief.criteria)

    def size(picked: list[EvidenceItem]) -> int:
        return len(canonical(assessment_request(brief, group, picked, evidence, None)))

    filled = fill(evidence, [c.criterion_id for c in group], size, budget)
    specific = [e for e in evidence if re.search(r"5 km|kg/hect|in tonnes|hectares", e.claim)]
    assert specific and all(e in filled for e in specific)
    assert size(filled) <= budget
    ksh = {e.url: e.title for e in evidence if "stadat_files/mez/hu/mez00" in e.url}
    for url in ("mez0012", "mez0015", "mez0018", "mez0071"):
        title = next(t for u, t in ksh.items() if url in u)
        assert "á" in title or "ö" in title, title
