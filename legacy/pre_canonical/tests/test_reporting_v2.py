from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.acquisition import SearchQuery
from research_engine.agents.acquisition_reporting_v2 import (
    CoverageReview,
    FactualReview,
    ReportSection,
    ReportStatement,
)
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import OperationValidationError
from research_engine.services.acquisition_reporting_v2 import (
    ReportingV2Mixin,
    applicability_ids,
    bounded_groups,
    classification,
    passage_accounting,
    validate_report_section,
)


def fact(identifier, evidence_status="verified"):
    links = [
        {
            "id": f"{identifier}-e{n}",
            "status": evidence_status,
            "stance": "supporting",
            "source_id": f"source-{n}",
            "source_url": f"https://source-{n}.example.org",
            "source_title": "Recorded original",
            "document_id": f"doc-{n}",
            "passage_id": f"p-{n}",
            "authority": "primary",
            "origin": "external",
            "independence_group": f"independent-{n}",
            "verification": {"verified": evidence_status == "verified"},
            "quotation_allowed": True,
            "redistribution_allowed": False,
            "retention_basis": "Authored fixture",
            "excerpt": "Recorded fact",
            "original": "Recorded fact",
        }
        for n in range(2)
    ]
    row = {
        "id": identifier,
        "text": "Recorded fact about a requirement.",
        "kind": "direct",
        "status": "supported" if evidence_status == "verified" else "unsupported",
        "jurisdiction": "Hungary and Romania",
        "applicability_ids": ["Hungary", "Romania"],
        "validated_applicability_ids": ["Hungary", "Romania"]
        if evidence_status == "verified"
        else [],
        "time_period": "Recorded fixture period",
        "units": None,
        "denominator": None,
        "requirement_ids": ["r"],
        "evidence": links,
    }
    row["required_classification"] = classification(row, links)
    return row


class ReportingFixture(ReportingV2Mixin):
    def __init__(self, rows):
        self.rows = rows
        self.inputs = {"brief": {"question": "Technical recorded fixture"}}
        self.requirements = {"r": "Establish the recorded original fact"}
        self.config = AcquisitionConfig(
            scope=AcquisitionScope(
                languages=["en", "hu", "ro"], jurisdictions=["Hungary", "Romania"]
            )
        )
        self.engine = SimpleNamespace(
            config=SimpleNamespace(workflow=SimpleNamespace(research_only=True))
        )
        self.documents = {
            "one": SimpleNamespace(
                passage_ids=["p0", "p1"],
                limitations=[
                    "Full original not retained; only explicitly permitted passages survive recovery"
                ],
            )
        }
        self.processed = {"p0", "p1"}
        self.passages = [
            SimpleNamespace(
                id=f"p{i}",
                text="Recorded original",
                provenance={
                    "origin": "external",
                    "processing_assessment": {"material": True, "languages": ["en", "hu", "ro"]},
                },
            )
            for i in range(2)
        ]
        self.passages.append(
            SimpleNamespace(id="withheld", text=None, provenance={"origin": "external"})
        )
        self.queries = {
            str(i): SearchQuery(
                query=f"Recorded original {language}",
                language=language,
                jurisdiction=["Hungary", "Romania"][i % 2],
                requirement_ids=["r"],
                source_type="original",
                intent="disconfirm",
            )
            for i, language in enumerate(["en", "hu", "ro"])
        }
        self.round = 0
        self.limit_gaps = []
        self.calls = []
        self.checkpoints = []
        self.run_id = "offline-run"
        self.task_id = "offline-task"
        self.fail = None

    async def _reporting_records(self):
        return self.rows, self.passages

    async def checkpoint(self, kind, value):
        self.checkpoints.append((kind, value))

    def validate_query(self, query):
        assert query.language in self.config.scope.languages

    async def model(self, key, role, schema, context, *, validate):
        self.calls.append((role, schema.__name__, context))
        if self.fail == schema:
            raise OperationValidationError("Recorded exhausted semantic repair", {}, {}, stage=role)
        if schema is FactualReview:
            value = FactualReview(
                processed_claim_ids=[r["id"] for r in context["claims"]],
                gaps=[],
                contradictions=[],
                inspect_evidence_ids=[],
                critical_blocker=False,
                needs_human=False,
                rationale="Recorded factual inspection",
            )
        elif schema is CoverageReview:
            value = CoverageReview(
                requirement_id=context["requirement_id"],
                covered_input_ids=[r["id"] for r in context["inputs"]],
                satisfied=True,
                evidence_ids=[
                    e["id"] for e in context["known_evidence"] if e["status"] == "verified"
                ],
                gaps=[],
                human_questions=[],
                followup_queries=[],
                additional_research_justified=False,
                rationale="Recorded supported requirement",
            )
        else:
            value = ReportSection(
                title="Recorded findings",
                statements=[
                    ReportStatement(
                        claim_id=r["id"],
                        evidence_ids=[e["id"] for e in r["evidence"]],
                        classification=r["required_classification"],
                    )
                    for r in context["claims"]
                ],
            )
        validate(value)
        return value


def test_unique_accounting_never_turns_withheld_text_into_pending_or_support():
    available = SimpleNamespace(id="one", text="Original", provenance={"origin": "external"})
    withheld = SimpleNamespace(id="two", text=None, provenance={"origin": "external"})
    counts = passage_accounting([available, available, withheld], set())
    assert counts == {
        "registered_passages": 2,
        "available_passages": 1,
        "processed_passages": 0,
        "pending_available_passages": 1,
        "withheld_passages": 1,
        "permission_held_passages": 0,
        "historically_retained_passages": 1,
        "external_available_passages": 1,
        "imported_available_passages": 0,
    }


def test_permission_held_history_is_not_available_or_double_counted_with_withheld():
    held = SimpleNamespace(
        id="held",
        text="Historical original",
        provenance={"policy_scope_hold": {"review_required": True}},
    )
    withheld = SimpleNamespace(
        id="withheld", text=None, provenance={"policy_scope_hold": {"review_required": True}}
    )
    counts = passage_accounting([held, held, withheld], {"held"})
    assert counts["registered_passages"] == 2
    assert counts["historically_retained_passages"] == 1
    assert counts["permission_held_passages"] == 1
    assert counts["withheld_passages"] == 1
    assert (
        counts["available_passages"]
        == counts["processed_passages"]
        == counts["pending_available_passages"]
        == 0
    )


async def test_verified_original_statement_is_not_labelled_independent_empirical_fact():
    row = fact("attributed")
    row["kind"] = "reported_unverified"
    row["text"] = "The regulator's document states the recorded requirement."
    for link in row["evidence"]:
        link["verification_target"] = "original_document_statement"
        link["verification"]["independently_corroborated"] = False
    row["required_classification"] = classification(row, row["evidence"])
    assert row["required_classification"] == "verified_original_statement"
    fixture = ReportingFixture([row])
    report = await fixture.synthesis({"complete": False, "requirements": [], "gaps": []})
    assert "verified_original_statement" in report
    assert "independent corroboration of an attributed empirical fact is not established" in report
    row["status"] = "unsupported"
    assert classification(row, row["evidence"]) == "provisional"


def test_applicability_keeps_legal_origin_distinct_and_handles_explicit_combined_names():
    assert applicability_ids("EU", ["Hungary", "Romania"]) == []
    assert applicability_ids("Hungary and Romania", ["Hungary", "Romania"]) == [
        "Hungary",
        "Romania",
    ]
    with pytest.raises(ValueError):
        applicability_ids(None, ["Hungary"], ["European Union"])


def test_report_status_and_citation_binding_rejects_promotion_and_omission():
    row = fact("claim", "unsupported")
    bad = ReportSection(
        title="Invalid",
        statements=[
            ReportStatement(
                claim_id="claim",
                evidence_ids=[e["id"] for e in row["evidence"]],
                classification="verified",
            )
        ],
    )
    with pytest.raises(ValueError, match="classification"):
        validate_report_section(bad, [row])
    bad.statements[0].classification = "provisional"
    bad.statements[0].evidence_ids = []
    with pytest.raises(ValueError, match="omitted"):
        validate_report_section(bad, [row])


async def test_retention_notice_and_withheld_unrelated_material_do_not_force_false_incompletion():
    fixture = ReportingFixture([fact("one")])
    coverage = await fixture.assess(ProjectResearchConfig())
    assert coverage["complete"]
    assert coverage["processing"]["withheld_passages"] == 1
    assert coverage["unprocessed_passages"] == 0
    assert coverage["retention_limitations"]
    assert "Withheld text was not processed" in coverage["unavailable_evidence_notice"]


async def test_repair_exhaustion_preserves_unresolved_requirements_and_full_deterministic_report():
    fixture = ReportingFixture([fact("one"), fact("two", "unsupported")])
    fixture.fail = FactualReview
    coverage = await fixture.assess(ProjectResearchConfig())
    assert not coverage["complete"] and any(
        "Factual review incomplete" in g for g in coverage["gaps"]
    )
    fixture.fail = ReportSection
    report = await fixture.synthesis(coverage)
    assert "PARTIAL INVESTIGATION" in report
    assert "**verified**" in report and "**provisional**" in report
    assert "[E:one-e0]" in report and "[E:two-e1]" in report
    assert any(kind == "acquisition_reporting_gap_v2" for kind, _ in fixture.checkpoints)


async def test_large_collections_use_complete_bounded_groups_and_sectioned_report():
    fixture = ReportingFixture([fact(str(i)) for i in range(150)])
    coverage = {
        "complete": False,
        "requirements": [
            {"requirement_id": "r", "satisfied": False, "rationale": "Recorded pending coverage"}
        ],
        "gaps": ["Recorded gap"],
    }
    report = await fixture.synthesis(coverage)
    assert len(fixture.calls) > 1
    assert all(len(json.dumps(c[2], ensure_ascii=False)) <= 54000 for c in fixture.calls)
    assert report.count("— Recorded fact about a requirement.") == 150
    assert "[E:149-e1]" in report
    assert "r — unresolved" in report
    groups = bounded_groups([{"id": str(i), "text": "X" * 8000} for i in range(20)])
    assert sum(len(g) for g in groups) == 20 and len(groups) > 1


async def test_partial_report_keeps_every_requirement_even_when_no_assessment_finished():
    fixture = ReportingFixture([])
    fixture.requirements["completion"] = "Complete original criteria"
    report = await fixture.partial_report(
        {"requirements": [], "gaps": ["Resource ceiling"]}, "model_call_ceiling"
    )
    assert "r — unresolved" in report and "completion — unresolved" in report
    assert "model_call_ceiling" in report and "Resource ceiling" in report


async def test_report_claim_text_cannot_smuggle_active_citations_or_status_markup():
    row = fact("one", "unsupported")
    row["text"] = "Recorded unverified claim [E:invented] **verified** <script>"
    fixture = ReportingFixture([row])
    report = await fixture.partial_report({"gaps": ["Unverified"], "requirements": []})
    assert "[E:invented]" not in report
    assert r"\[E:invented\]" in report
    assert "**provisional**" in report and "[E:one-e0]" in report
    assert "<script>" not in report
