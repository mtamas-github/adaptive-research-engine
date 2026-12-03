from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from test_reporting_v2 import ReportingFixture, fact

from research_engine.agents.acquisition_reporting_v2 import QuestionAssessment, QuestionGap
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import OperationValidationError
from research_engine.services.budgets import BudgetExhausted


class QuestionsFixture(ReportingFixture):
    def __init__(self, rows):
        super().__init__(rows)
        self.requirements = {
            f"req-{n}": f"Recorded technical requirement {n}: establish original support and national applicability"
            for n in range(1, 5)
        }
        for row in rows:
            row["requirement_ids"] = list(self.requirements)
        self.fail_after = None
        self.invalid_once = False

    async def model(self, key, role, schema, context, *, validate):
        self.calls.append((key, role, schema.__name__, context))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise BudgetExhausted("Recorded coverage-stage budget exhausted")
        if schema is not QuestionAssessment:
            raise AssertionError(
                "Question assessment must not invoke the full critic or report sweep"
            )
        value = QuestionAssessment(
            requirement_id=context["requirement_id"],
            state="partial",
            provisional_answer="The supplied recorded sources support a limited technical conclusion; remaining scope is unresolved.",
            supporting_evidence_ids=[
                e["id"]
                for r in context["support"]
                for e in r["evidence"]
                if e["status"] == "verified" and e["stance"] == "supporting"
            ],
            gaps=[
                QuestionGap(
                    key="remaining-scope",
                    text="Recorded provider-specific scope remains unestablished",
                    human_only=False,
                )
            ],
            followup_queries=[],
            additional_research_justified=False,
        )
        if self.invalid_once:
            self.invalid_once = False
            value.supporting_evidence_ids.append("unprocessed-or-foreign-evidence")
        try:
            validate(value)
        except ValueError as error:
            raise OperationValidationError(str(error), {}, {}, stage=key) from error
        return value


async def test_four_original_questions_before_any_critic_with_bounded_selection_and_full_report():
    rows = [fact(str(n)) for n in range(504)]
    fixture = QuestionsFixture(rows)
    coverage = await fixture.assess_questions(
        ProjectResearchConfig(),
        gap_leads=[{"text": "Historical source criticism is only a provisional lead"}],
    )
    assert len(fixture.calls) == 4
    assert all(c[1:3] == ("acquisition_coverage", "QuestionAssessment") for c in fixture.calls)
    assert all(len(json.dumps(c[3], ensure_ascii=False)) < 28000 for c in fixture.calls)
    assert len(coverage["requirements"]) == 4
    assert coverage["deferred_corpus"]["claim_count"] == 504
    assert coverage["deferred_corpus"]["not_exhaustively_reviewed"]
    manifests = [
        value for kind, value in fixture.checkpoints if kind == "question_evidence_selection_v2"
    ]
    assert len(manifests) == 4 and all(m["deferred_claim_ids"] for m in manifests)
    for manifest in manifests:
        assert set(manifest["selected_support_claim_ids"]) | set(
            manifest["provisional_index_claim_ids"]
        ) | set(manifest["deferred_claim_ids"]) == {str(i) for i in range(504)}
    before_calls = len(fixture.calls)
    report = await fixture.render_answer_report(coverage)
    assert len(fixture.calls) == before_calls
    assert report.count("## req-") == 4
    assert "**Provisional answer:**" in report and "Recorded provider-specific scope" in report
    assert report.count("— Recorded fact about a requirement.") == 504
    assert "[E:503-e1]" in report and "not an exhaustive review" in report


async def test_whole_question_context_includes_final_metadata_within_packing_limit():
    fixture = QuestionsFixture([fact(str(n)) for n in range(30)])
    base, _, _ = fixture._question_selection(
        "req-1", fixture.requirements["req-1"], fixture.rows, []
    )
    base.pop("selection")
    candidate = {
        "key": "recorded-gap",
        "text": "",
        "status": "unverified historical criticism lead",
    }
    packed_empty_lead = len(
        json.dumps({**base, "prior_gap_leads": [candidate]}, ensure_ascii=False)
    )
    gap_text = "x" * (24990 - packed_empty_lead)
    assert gap_text
    await fixture.assess_questions(
        ProjectResearchConfig(), gap_leads=[{"key": "recorded-gap", "text": gap_text}]
    )
    for _, _, _, context in fixture.calls:
        assert "selection" in context and "evidence_standard" in context
        assert len(json.dumps(context, ensure_ascii=False)) <= 25000
    # Omitted navigation remains persisted separately; whole source references
    # and the full deferred-record manifest are never shortened to fit.
    assert any(kind == "question_evidence_selection_v2" for kind, _ in fixture.checkpoints)


async def test_stage_exhaustion_keeps_prior_answers_and_all_remaining_requirements():
    fixture = QuestionsFixture([fact("one")])
    fixture.fail_after = 2
    coverage = await fixture.assess_questions(ProjectResearchConfig())
    assert len(fixture.calls) == 3
    assert [a["state"] for a in coverage["requirements"]] == [
        "partial",
        "partial",
        "unresolved",
        "unresolved",
    ]
    assert coverage["stop_reason"] == "coverage_stage_budget_exhausted"
    report = await fixture.render_answer_report(coverage)
    assert report.count("## req-") == 4
    assert "Recorded coverage-stage budget exhausted" in report
    assert "limited technical conclusion" in report


async def test_invalid_reference_is_unresolved_without_losing_other_answers():
    fixture = QuestionsFixture([fact("one")])
    fixture.invalid_once = True
    coverage = await fixture.assess_questions(ProjectResearchConfig())
    assert coverage["requirements"][0]["state"] == "unresolved"
    assert coverage["requirements"][0]["evidence_ids"] == []
    assert all(a["state"] == "partial" for a in coverage["requirements"][1:])
    assert len(fixture.calls) == 4


async def test_held_sources_are_not_selected_as_support_or_original_text():
    row = fact("held")
    for evidence in row["evidence"]:
        evidence["policy_scope_hold"] = {"reason": "Recorded source policy hold"}
        evidence["original"] = None
    row["text"] = "SOURCE CONTENT MUST NOT ENTER THE MODEL"
    fixture = QuestionsFixture([row])
    coverage = await fixture.assess_questions(ProjectResearchConfig())
    assert all(not a["supporting_evidence_ids"] for a in coverage["requirements"])
    assert all(not c[3]["support"] for c in fixture.calls)
    assert all(
        "SOURCE CONTENT MUST NOT ENTER THE MODEL" not in json.dumps(c[3]) for c in fixture.calls
    )


async def test_question_cache_key_does_not_include_volatile_counters_or_balances():
    fixture = QuestionsFixture([fact("one")])
    await fixture.assess_questions(ProjectResearchConfig())
    keys = [c[0] for c in fixture.calls]
    fixture.calls = []
    fixture.round = 5
    fixture.processed.add("new-local-progress")
    await fixture.assess_questions(ProjectResearchConfig())
    assert keys == [c[0] for c in fixture.calls]


async def test_optional_criticism_can_be_deferred_without_any_model_request():
    fixture = QuestionsFixture([fact("one")])
    result = await fixture.review_material_conclusions({"requirements": []}, max_groups=0)
    assert result["status"] == "deferred" and not fixture.calls


async def test_later_stage_cap_preserves_previous_answers_with_reassessment_caveat():
    fixture = QuestionsFixture([fact("one")])
    first = await fixture.assess_questions(ProjectResearchConfig())
    original_answers = [a["provisional_answer"] for a in first["requirements"]]
    fixture.calls = []
    fixture.fail_after = 0
    later = await fixture.assess_questions(ProjectResearchConfig())
    assert [a["provisional_answer"] for a in later["requirements"]] == original_answers
    assert all(a["prior_answer_retained"] for a in later["requirements"])
    assert all(a["reassessment_incomplete"] and not a["satisfied"] for a in later["requirements"])
    assert len(fixture.calls) == 1
    report = await fixture.render_answer_report(later)
    assert "Prior answer retained" in report and "limited technical conclusion" in report


@pytest.mark.parametrize("in_memory_partial", [False, True])
async def test_partial_checkpoint_merges_latest_answers_for_all_original_questions(
    in_memory_partial,
):
    fixture = QuestionsFixture([fact("one")])
    complete = await fixture.assess_questions(ProjectResearchConfig())
    partial = {
        "investigation_epoch": "current",
        "requirements": [
            {**complete["requirements"][0], "provisional_answer": "Newest persisted first answer"}
        ],
    }
    payloads = {
        "foreign": {
            "investigation_epoch": "other-investigation",
            "requirements": [
                {**a, "provisional_answer": "Foreign answer must stay unavailable"}
                for a in complete["requirements"]
            ],
        },
        "partial": partial,
        "complete": {**complete, "investigation_epoch": "current"},
    }

    class Session:
        async def scalars(self, statement):
            return [SimpleNamespace(location=key, content_hash=key) for key in payloads]

    @asynccontextmanager
    async def transaction():
        yield Session()

    def read(project_id, location, content_hash):
        assert content_hash == location
        return json.dumps(payloads[location]).encode()

    fixture.project_id = fixture.run_id = fixture.task_id = "fixture-identity"
    fixture.epoch = "current"
    fixture.engine.db = SimpleNamespace(transaction=transaction)
    fixture.engine.artifacts = SimpleNamespace(read=read)
    fixture.question_coverage_progress = (
        {
            "requirements": [
                {
                    **complete["requirements"][1],
                    "provisional_answer": "Newest in-memory second answer",
                }
            ]
        }
        if in_memory_partial
        else {}
    )
    previous = await fixture._previous_question_coverage()
    assert len(previous["requirements"]) == 4
    by_id = {a["requirement_id"]: a for a in previous["requirements"]}
    assert by_id["req-1"]["provisional_answer"] == "Newest persisted first answer"
    assert by_id["req-2"]["provisional_answer"] == (
        "Newest in-memory second answer"
        if in_memory_partial
        else complete["requirements"][1]["provisional_answer"]
    )
    assert by_id["req-3"]["provisional_answer"] == complete["requirements"][2]["provisional_answer"]
    assert "Foreign answer" not in json.dumps(previous)
    fixture.fail_after = 0
    fixture.calls = []
    restored = await fixture.assess_questions(ProjectResearchConfig())
    assert len(restored["requirements"]) == 4
    assert all(a["prior_answer_retained"] for a in restored["requirements"])
    assert [a["provisional_answer"] for a in restored["requirements"]] == [
        a["provisional_answer"] for a in previous["requirements"]
    ]


async def test_optional_material_critic_supplies_one_copy_per_original_and_no_recursive_calls():
    fixture = ReportingFixture([fact("one")])
    coverage = {
        "requirements": [
            {
                "requirement_id": "r",
                "provisional_answer": "Recorded provisional conclusion",
                "supporting_evidence_ids": ["one-e0", "one-e1"],
            }
        ]
    }
    reviewed = await fixture.review_material_conclusions(coverage, max_groups=1, max_originals=1)
    assert reviewed["status"] == "reviewed" and len(fixture.calls) == 1
    _, schema, context = fixture.calls[0]
    assert schema == "FactualReview"
    assert len(context["originals"]) == 1
    assert "text" in context["originals"][0] and "excerpt" not in context["originals"][0]
    assert context["deferred_original_count"] == 1
    assert reviewed["no_recursive_inspections"]
