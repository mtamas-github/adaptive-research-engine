"""Unpaid orchestration regressions with explicitly simulated research answers.

No database, provider or evidence records are created by these control-flow tests.
"""

from __future__ import annotations

import copy
import uuid
from types import SimpleNamespace as N

import pytest

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope
from research_engine.agents.acquisition import SearchPage, SearchQuery, SearchResult
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import acquisition_questions as questions
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.search import request_key, request_parameters


def query(text="Targeted current original law", *, language="en", jurisdiction="Scope A"):
    return SearchQuery(
        query=text,
        requirement_ids=["r1"],
        language=language,
        jurisdiction=jurisdiction,
        source_type="original",
        intent="original",
    )


def coverage(*, followups=None, supported=False, claim_count=100):
    rows = []
    for key in ["r1", "r2"]:
        rows.append(
            {
                "requirement_id": key,
                "requirement": f"Original simulated question {key}",
                "state": "supported" if supported else "unresolved",
                "satisfied": supported,
                "provisional_answer": "SIMULATION: supported original statement"
                if supported
                else "SIMULATION: original question remains unresolved",
                "supporting_evidence_ids": [f"synthetic-{key}-support"] if supported else [],
                "evidence_ids": [f"synthetic-{key}-support"] if supported else [],
                "gaps": []
                if supported
                else [
                    {
                        "key": f"{key}:material-original",
                        "text": "Current original law and permission scope remain unresolved",
                        "human_only": False,
                        "requirement_id": key,
                    }
                ],
            }
        )
    return {
        "complete": supported,
        "requirements": rows,
        "question_gaps": [g for r in rows for g in r["gaps"]],
        "gaps": [],
        "human_questions": [],
        "followup_queries": [q.model_dump(mode="json") for q in followups or []],
        "additional_research_justified": bool(followups),
        "stop_reason": "coverage_satisfied" if supported else "requirements_unresolved",
        "deferred_corpus": {
            "pending_passage_ids": ["historical-pending"],
            "claim_count": claim_count,
            "not_exhaustively_reviewed": True,
        },
    }


class SimulatedController:
    def __init__(self, answers, *, fail=None, saved_state=None):
        self.events = []
        self.answers = [copy.deepcopy(a) for a in answers]
        self.assessments = 0
        self.fail = fail
        self.remaining_selected = False
        self.saved_state = copy.deepcopy(saved_state) if saved_state else {}
        self.approved_leads = []
        self.config = AcquisitionConfig(
            scope=AcquisitionScope(languages=["en"], jurisdictions=["Scope A"]), max_rounds=6
        )
        self.config_hash = "unchanged-frozen-config"
        self.project_id, self.run_id, self.task_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        self.epoch = "unchanged-epoch"
        self.round = 2
        self.started = 1234.0
        self.active_seconds = 3100.0
        self.model_calls_consumed = 88
        self.wave = 1
        self.attempt_count = 1
        self.processed = {"previously-processed"}
        self.pending = {"historical-pending"}
        self.documents = {
            "historical": N(document_id=str(uuid.uuid4()), passage_ids=["historical-pending"])
        }
        self.queries = {}
        self.requirements = {
            "r1": "Original simulated question one",
            "r2": "Original simulated question two",
        }
        self.inputs = {"brief": {"question": "SIMULATION ONLY"}, "document_manifests": []}
        self.limit_gaps = []
        self.engine = N(config=N(research=N(source_urls=[])))

    async def _revision(self):
        self.events.append(("revision", {}))

    async def load_inputs(self, *args):
        self.events.append(("inputs", {}))

    async def restore_processing_v2(self):
        self.events.append(("restore_processing", {}))

    async def checkpoint(self, kind, value):
        self.events.append(("checkpoint", {"kind": kind, "value": copy.deepcopy(value)}))
        if kind == "acquisition_question_state":
            self.saved_state = copy.deepcopy(value)

    async def assess_questions(self, pc, **kwargs):
        self.events.append(("assess", kwargs))
        result = copy.deepcopy(self.answers[min(self.assessments, len(self.answers) - 1)])
        self.assessments += 1
        self.question_coverage_progress = result
        return result

    def validate_query(self, value):
        assert value.language in self.config.scope.languages
        assert set(value.requirement_ids) <= set(self.requirements)

    async def search(self, value):
        self.events.append(("search", {"query": value.query}))
        if self.fail == "acquisition":
            raise BudgetExhausted("SIMULATED acquisition stage guard")
        self.queries[request_key(request_parameters(value, self.config))] = value
        return SearchPage(
            results=[
                SearchResult(
                    url="https://fixture.example.org/new-original", title="New targeted original"
                )
            ]
        )

    async def acquire(self, url, title, *args, **kwargs):
        self.events.append(("acquire", {"url": url, "local": kwargs.get("local")}))
        self.documents[url] = N(document_id=str(uuid.uuid4()), passage_ids=["new-targeted-passage"])

    async def extract(self, **kwargs):
        self.events.append(("extract", kwargs))
        if self.fail == "extraction":
            raise BudgetExhausted("SIMULATED extraction stage guard")
        return {"processed_in_cycle": 2, "pending_available": int(self.remaining_selected)}

    async def verify(self, **kwargs):
        self.events.append(("verify", kwargs))
        if self.fail == "verification":
            raise BudgetExhausted("SIMULATED verification stage guard")
        return {"groups_processed": 1, "completed_selected_links": 2, "remaining_selected_links": 0}

    async def render_answer_report(self, value, **kwargs):
        self.events.append(
            ("report", {"requirements": [r["requirement_id"] for r in value["requirements"]]})
        )
        return "# SIMULATED QUESTION REPORT\n" + "\n".join(
            r["requirement_id"] + ": " + r["provisional_answer"] for r in value["requirements"]
        )

    async def review_material_conclusions(self, value, **kwargs):
        self.events.append(("critic", kwargs))
        if self.fail == "criticism":
            raise BudgetExhausted("SIMULATED optional criticism guard")
        return {"status": "completed", "gaps": [], "critical_blocker": False}


@pytest.fixture
def fake_persistence(monkeypatch):
    async def restore(c):
        c.events.append(("restore", {}))

    async def load(c):
        return copy.deepcopy(c.saved_state) or {
            "round": c.round,
            "attempted_work": [],
            "completed_queries": [],
            "deferred_stages": [],
            "gap_leads": [],
            "coverage": {},
        }

    async def leads(c):
        return copy.deepcopy(c.approved_leads)

    monkeypatch.setattr(EvidenceAcquisition, "restore", restore)
    monkeypatch.setattr(questions, "load_question_state", load)
    monkeypatch.setattr(questions, "_approved_leads", leads)


def test_gap_deduplication_keeps_original_observations_and_distinct_scope():
    common = {"requirement_id": "r1", "jurisdiction": "Scope A", "human_only": False}
    rows = [
        {**common, "key": "one", "text": "Current original authorisation law remains unavailable."},
        {**common, "key": "two", "text": "CURRENT original authorisation law remains unavailable!"},
        {
            **common,
            "key": "one",
            "text": "Current original authorisation law remains unavailable.",
            "jurisdiction": "Scope B",
        },
        {
            **common,
            "key": "one",
            "text": "Current original authorisation law remains unavailable.",
            "human_only": True,
        },
        {
            **common,
            "key": "one",
            "text": "Current original authorisation law remains unavailable.",
            "requirement_id": "r2",
        },
    ]
    result = questions.deduplicate_gaps(rows)
    assert len(result) == 4 and len(result[0]["observations"]) == 2
    assert {r["text"] for r in result[0]["observations"]} == {rows[0]["text"], rows[1]["text"]}
    assert all(g["provisional"] for g in result)


def test_progress_ignores_corpus_growth_and_answer_wording_but_tracks_question_support():
    first = coverage(claim_count=100)
    churn = coverage(claim_count=500)
    churn["requirements"][0]["provisional_answer"] = (
        "SIMULATION: same unresolved question rephrased"
    )
    assert questions.progress_signature(first) == questions.progress_signature(churn)
    assert questions.progress_signature(first) != questions.progress_signature(
        coverage(supported=True)
    )


def test_query_work_deduplicates_overlapping_observations_without_collapsing_other_scope():
    gaps = [
        {
            "key": "original-law",
            "text": "Current original law unavailable",
            "requirement_id": "r1",
            "human_only": False,
        }
    ]
    assert questions.query_work_key(query(), gaps) == questions.query_work_key(
        query("  TARGETED  CURRENT original LAW "), gaps + copy.deepcopy(gaps)
    )
    assert questions.query_work_key(query(), gaps) != questions.query_work_key(
        query(language="fr"), gaps
    )
    assert questions.query_work_key(query(), gaps) != questions.query_work_key(
        query(jurisdiction="Scope B"), gaps
    )


async def test_question_assessment_precedes_targeted_search_and_bounded_processing(
    fake_persistence,
):
    c = SimulatedController([coverage(followups=[query()]), coverage(supported=True)])
    before = (c.started, c.active_seconds, c.model_calls_consumed, c.wave, c.attempt_count)
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    actions = [
        name
        for name, _ in c.events
        if name in {"assess", "search", "extract", "verify", "report", "critic"}
    ]
    assert actions[:4] == ["assess", "search", "extract", "verify"]
    assert actions.index("report") < actions.index("critic")
    extraction = next(value for name, value in c.events if name == "extract")
    verification = next(value for name, value in c.events if name == "verify")
    assert extraction["max_batches"] == 2 and extraction["verification_max_groups"] == 0
    assert extraction["source_document_ids"] and extraction["requirement_ids"] == {"r1"}
    assert (
        verification["max_groups"] == 2
        and verification["source_document_ids"] == extraction["source_document_ids"]
    )
    assert outcome.complete and not outcome.technical_failure
    assert c.round == 3 and before == (
        c.started,
        c.active_seconds,
        c.model_calls_consumed,
        c.wave,
        c.attempt_count,
    )
    assert c.pending == {"historical-pending"}


@pytest.mark.parametrize("failed_stage", ["extraction", "verification", "criticism"])
async def test_optional_stage_guards_still_preserve_report_for_every_question(
    fake_persistence, failed_stage
):
    c = SimulatedController([coverage(followups=[query()]), coverage()], fail=failed_stage)
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert not outcome.technical_failure and not outcome.complete
    assert "r1:" in outcome.result.report and "r2:" in outcome.result.report
    assert any(r["stage"] == failed_stage for r in outcome.coverage["deferred_stages"])
    assert any(
        name == "checkpoint" and value["kind"] == "acquisition_answer_report"
        for name, value in c.events
    )
    assert c.pending == {"historical-pending"}


async def test_more_claims_without_question_progress_stops_without_discarding_pending(
    fake_persistence,
):
    c = SimulatedController(
        [
            coverage(followups=[query()], claim_count=100),
            coverage(followups=[query()], claim_count=1000),
        ]
    )
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert outcome.coverage["stop_reason"] == "no_answer_progress"
    assert len([e for e in c.events if e[0] == "search"]) == 1
    assert c.pending == {"historical-pending"}
    assert c.saved_state["coverage"]["deferred_corpus"]["pending_passage_ids"] == [
        "historical-pending"
    ]


async def test_completed_query_work_is_not_repeated_after_same_controller_recovery(
    fake_persistence,
):
    c = SimulatedController([coverage(followups=[query()]), coverage(followups=[query()])])
    await questions.run_questions(c, {}, [], ProjectResearchConfig())
    initial_searches = len([e for e in c.events if e[0] == "search"])
    initial_extractions = len([e for e in c.events if e[0] == "extract"])
    await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert len([e for e in c.events if e[0] == "search"]) == initial_searches == 1
    assert len([e for e in c.events if e[0] == "extract"]) == initial_extractions == 1
    assert c.round == 3 and c.model_calls_consumed == 88


def test_shared_broad_gap_does_not_suppress_materially_different_original_searches():
    gaps = [
        {
            "key": "r1:original-law",
            "text": "Original current authorisation law and register evidence",
            "requirement_id": "r1",
            "human_only": False,
        }
    ]
    assert questions.query_work_key(
        query("Securities service authorisation law consolidated"), gaps
    ) != questions.query_work_key(
        query("Crowdfunding original register passport permissions"), gaps
    )


def test_new_gap_keys_or_larger_corpus_are_not_answer_improvement():
    before = coverage(claim_count=100)
    after = coverage(claim_count=1000)
    for row in after["requirements"]:
        row["provisional_answer"] = "SIMULATION: rephrased uncertainty"
        row["gaps"].append(
            {"key": "newly-rephrased-gap", "text": "Same unresolved need", "human_only": False}
        )
    assert not questions.answers_improved(before, after)
    after["requirements"][0]["gaps"] = []
    assert questions.answers_improved(before, after)


async def test_cached_imports_are_available_before_v2_receipt_replay(fake_persistence):
    c = SimulatedController([coverage(supported=True)])
    c.inputs["document_manifests"] = [
        {
            "hash": "cached-fixture-hash",
            "title": "User-imported unverified fixture",
            "path": "/tmp/unread-synthetic-fixture.txt",
        },
        {"excluded": "Excluded fixture remains unavailable"},
    ]
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    events = [name for name, _ in c.events]
    assert events.index("acquire") < events.index("restore_processing")
    assert "Excluded fixture remains unavailable" in c.limit_gaps
    assert not any(name == "search" for name, _ in c.events)
    assert outcome.complete


async def test_failed_processing_frontier_resumes_without_repeating_completed_search(
    fake_persistence,
):
    c = SimulatedController([coverage(followups=[query()]), coverage()], fail="extraction")
    await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert c.saved_state["pending_processing"]
    search_count = len([e for e in c.events if e[0] == "search"])
    c.fail, c.assessments = None, 0
    c.answers = [coverage(followups=[query()]), coverage(supported=True)]
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert len([e for e in c.events if e[0] == "search"]) == search_count == 1
    assert len([e for e in c.events if e[0] == "extract"]) == 2
    assert c.round == 3 and not c.saved_state["pending_processing"]
    assert outcome.complete


async def test_successful_bounded_processing_preserves_selected_pending_frontier(fake_persistence):
    c = SimulatedController([coverage(followups=[query()]), coverage()])
    c.remaining_selected = True
    await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert c.saved_state["pending_processing"]
    frontier = c.saved_state["pending_processing"][0]
    assert frontier["document_ids"] and frontier["requirement_ids"] == ["r1"]
    assert c.pending == {"historical-pending"}


async def test_crash_active_frontier_becomes_recoverable_without_new_search(fake_persistence):
    frontier = {
        "document_ids": [str(uuid.uuid4())],
        "requirement_ids": ["r1"],
        "focus_text": "Targeted original question",
    }
    c = SimulatedController(
        [coverage(), coverage(supported=True)],
        saved_state={
            "round": 4,
            "attempted_work": [],
            "completed_queries": [],
            "deferred_stages": [],
            "gap_leads": [],
            "active_processing": frontier,
        },
    )
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert not any(name == "search" for name, _ in c.events)
    extraction = next(value for name, value in c.events if name == "extract")
    assert extraction["source_document_ids"] == set(frontier["document_ids"])
    assert c.round == 4 and outcome.complete


async def test_queued_distinct_queries_survive_round_workset_boundary(fake_persistence):
    first, second = query("First exact original law"), query("Second specific provider register")
    partial = coverage()
    partial["requirements"][0].update(
        state="partial", supporting_evidence_ids=["synthetic-new-support"]
    )
    c = SimulatedController(
        [coverage(followups=[first, second]), partial, coverage(supported=True)]
    )
    c.config.queries_per_round = 1
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    searched = [value["query"] for name, value in c.events if name == "search"]
    assert searched == [first.query, second.query]
    assert c.round == 4 and outcome.complete


async def test_optional_critic_human_flag_blocks_completion_without_gap_text(fake_persistence):
    c = SimulatedController([coverage(supported=True)])

    async def review(value, **kwargs):
        return {
            "status": "completed",
            "gaps": [],
            "reviews": [],
            "critical_blocker": False,
            "needs_human": True,
        }

    c.review_material_conclusions = review
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert not outcome.complete and not outcome.technical_failure
    assert outcome.coverage["stop_reason"] == "material_conclusion_deficiencies"
    assert outcome.coverage["human_questions"]
    assert outcome.coverage["material_criticism"]["needs_human"] is True
    assert "r1:" in outcome.result.report and "r2:" in outcome.result.report


async def test_validated_nested_critic_conflicts_survive_without_gap_text(fake_persistence):
    c = SimulatedController([coverage(supported=True)])
    conflicts = [
        {
            "supporting_evidence_id": "simulated-validated-support",
            "opposing_evidence_id": "simulated-validated-opposition",
            "text": "SIMULATED validated same-claim original-evidence conflict",
        }
    ]

    async def review(value, **kwargs):
        # Simulates the already validated result of review_material_conclusions;
        # no genuine evidence or agricultural finding is created by this fixture.
        return {
            "status": "completed",
            "gaps": [],
            "critical_blocker": False,
            "reviews": [{"gaps": [], "contradictions": conflicts, "needs_human": False}],
        }

    c.review_material_conclusions = review
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert not outcome.complete and not outcome.technical_failure
    assert outcome.coverage["stop_reason"] == "material_conclusion_deficiencies"
    assert outcome.coverage["contradictions"] == conflicts
    assert outcome.coverage["material_criticism"]["reviews"][0]["contradictions"] == conflicts
    assert "r1:" in outcome.result.report and "r2:" in outcome.result.report


async def test_mid_assessment_infrastructure_failure_preserves_answers_and_remaining_questions(
    fake_persistence,
):
    c = SimulatedController([coverage()])
    c.requirements["r3"] = "Third original simulated question"
    completed = copy.deepcopy(coverage(supported=True)["requirements"])
    completed[0]["provisional_answer"] = "SIMULATION: completed first answer preserved exactly"
    completed[1]["provisional_answer"] = "SIMULATION: completed second answer preserved exactly"

    async def assess(pc, **kwargs):
        c.question_coverage_progress = {"complete": False, "requirements": copy.deepcopy(completed)}
        raise OSError("SIMULATED infrastructure failure after two durable question answers")

    c.assess_questions = assess
    outcome = await questions.run_questions(c, {}, [], ProjectResearchConfig())
    assert outcome.technical_failure and not outcome.complete
    assert outcome.coverage["stop_reason"] == "technical_processing_failure"
    rows = {row["requirement_id"]: row for row in outcome.coverage["requirements"]}
    assert set(rows) == set(c.requirements) == {"r1", "r2", "r3"}
    assert len(outcome.coverage["requirements"]) == 3
    assert rows["r1"]["provisional_answer"] == completed[0]["provisional_answer"]
    assert rows["r2"]["supporting_evidence_ids"] == completed[1]["supporting_evidence_ids"]
    assert rows["r3"]["state"] == "unresolved" and not rows["r3"]["satisfied"]
    assert all(key + ":" in outcome.result.report for key in c.requirements)
    assert completed[0]["provisional_answer"] in outcome.result.report
    assert completed[1]["provisional_answer"] in outcome.result.report
    assert not any(name in {"search", "extract", "verify", "critic"} for name, _ in c.events)
    assert c.pending == {"historical-pending"}
