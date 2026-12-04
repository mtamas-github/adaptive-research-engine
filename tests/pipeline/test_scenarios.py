"""End-to-end scenarios for the replacement pipeline (plan §6).

Each scenario runs ``pipeline.loop.run`` against a disposable PostgreSQL database
with fakes only at the model/search/fetch boundary, then asserts the whole
``RunOutcome``. They are expected to fail with NotImplementedError until phase 3;
``strict`` xfail turns an unexpected pass into a failure so the marker gets removed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

import pytest
from pipeline_fakes import (
    FakeWeb,
    ScriptedModel,
    SimulatedCrash,
    assess_from_evidence,
    calls_by_role,
    extract_each_passage,
    html,
    http_error,
    invalid_json,
    plan_nothing,
    plan_queries,
    verify_all,
    write_per_evidence,
)

from research_engine.config import ModelProfile
from research_engine.db.models import ResearchProject
from research_engine.db.session import Database
from research_engine.pipeline.boundary import Role
from research_engine.pipeline.brief import Brief, Criterion, Limits, SourcePolicy
from research_engine.pipeline.loop import Deps, run
from research_engine.pipeline.outcome import CriterionStatus, ReportKind, StopReason

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xfail(
        raises=NotImplementedError, strict=True, reason="Pipeline loop arrives in phase 3"
    ),
]

ROLES: tuple[Role, ...] = ("planner", "extractor", "verifier", "assessor", "writer")
PERMITTED = "stats.example.gov"
DENIED = "bank.example.com"
STAGE_ORDER: tuple[Role, ...] = ("planner", "extractor", "verifier", "assessor", "writer")


def profile(price_per_million: float = 0.1) -> ModelProfile:
    return ModelProfile(
        provider="openai",
        model="fictional-offline",
        api_key_env="OFFLINE_UNUSED",
        input_per_million=price_per_million,
        output_per_million=price_per_million,
        max_output_tokens=4096,
        max_context_chars=60_000,
        timeout=30,
        retries=2,
    )


def default_handlers() -> dict:
    return {
        "planner": plan_queries(("agricultural loan terms", "en")),
        "extractor": extract_each_passage(),
        "verifier": verify_all(),
        "assessor": assess_from_evidence(),
        "writer": write_per_evidence(),
    }


def two_page_web() -> FakeWeb:
    return FakeWeb(
        pages={
            f"https://{PERMITTED}/loans": html(
                "Loans", "The programme offers loans up to 50 million HUF [c1] [c2]."
            ),
            f"https://{PERMITTED}/hitel": html(
                "Hitel", "A program legfeljebb 50 millió forint hitelt kínál [c1] [c2]."
            ),
        },
        results_by_language={
            "en": [f"https://{PERMITTED}/loans"],
            "hu": [f"https://{PERMITTED}/hitel"],
        },
    )


@dataclass
class Harness:
    database: Database
    project: ResearchProject
    storage: Path

    def brief(self, *, criteria: int = 2, **limits: object) -> Brief:
        return Brief(
            project_id=self.project.id,
            question="What agricultural financing is available, and on what terms?",
            criteria=tuple(
                Criterion(f"c{i}", f"Fixture criterion {i}") for i in range(1, criteria + 1)
            ),
            required_languages=("en", "hu"),
            jurisdiction="Hungary",
            source_policy=SourcePolicy(
                permitted_hosts=frozenset({PERMITTED}), denied_hosts=frozenset({DENIED})
            ),
            limits=replace(
                Limits(max_usd=Decimal("2"), max_active_seconds=600, max_rounds=3), **limits
            ),
        )

    def deps(self, model: ScriptedModel, web: FakeWeb, price: float = 0.1) -> Deps:
        return Deps(
            db=self.database,
            storage_dir=self.storage,
            profiles={role: profile(price) for role in ROLES},
            model=model,
            search=web,
            fetch=web,
        )


@pytest.fixture
def harness(database: Database, project: ResearchProject, tmp_path: Path) -> Harness:
    return Harness(database, project, tmp_path / "projects")


# 1 ------------------------------------------------------------------------- R09
async def test_cold_start_searches_every_required_language_without_model_queries(harness):
    model = ScriptedModel({**default_handlers(), "planner": plan_nothing()})
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert web.languages_searched() >= {"en", "hu"}
    assert outcome.searched_languages >= {"en", "hu"}
    assert outcome.searches >= 2
    assert outcome.documents >= 1
    assert outcome.report in {ReportKind.NARRATIVE, ReportKind.PARTIAL_NARRATIVE}


# 2 -------------------------------------------------------------------- happy path
async def test_answered_in_first_round_writes_narrative(harness):
    model = ScriptedModel(
        {**default_handlers(), "planner": plan_queries(("loans", "en"), ("hitel", "hu"))}
    )
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert outcome.stop is StopReason.ANSWERED
    assert outcome.rounds == 1
    assert model.count("assessor") == 1
    assert all(c.status is CriterionStatus.ANSWERED for c in outcome.criteria.values())
    assert outcome.verified_links >= 2
    assert outcome.report is ReportKind.NARRATIVE
    assert outcome.rejected_statements == 0
    assert "Finding" in outcome.report_markdown
    assert outcome.review_reason is None
    assert outcome.unknown_exposure == 0
    assert outcome.dispatches == len(model.calls) + len(web.searches)


# 3 ----------------------------------------------------------------- policy denial
async def test_all_results_denied_by_policy_gives_honest_no_evidence_report(harness):
    web = FakeWeb(
        pages={f"https://{DENIED}/agri-loan": html("Loan", "Rate 3% [c1] [c2]")},
        results_by_language={
            "en": [f"https://{DENIED}/agri-loan"],
            "hu": [f"https://{DENIED}/agri-loan"],
        },
    )
    model = ScriptedModel(
        {
            **default_handlers(),
            "assessor": assess_from_evidence([("agricultural loan terms", "en")]),
        }
    )

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert web.fetches == []
    assert model.count("extractor") == 0
    assert outcome.stop is StopReason.NO_USEFUL_ACTION
    assert outcome.report is ReportKind.NO_EVIDENCE
    assert DENIED in outcome.report_markdown
    assert outcome.review_reason is None


# 4 ------------------------------------------------------------------ budget limit
async def test_budget_limit_stops_research_but_report_uses_reserve(harness):
    web = FakeWeb(
        pages={
            f"https://{PERMITTED}/loans": html("Loans", "Loans up to 50 million HUF [c1]."),
            f"https://{PERMITTED}/hitel": html("Hitel", "Kamat 3 százalék [c2]."),
        },
        results_by_language={
            "en": [f"https://{PERMITTED}/loans"],
            "hu": [f"https://{PERMITTED}/hitel"],
        },
    )
    model = ScriptedModel(
        {
            **default_handlers(),
            "planner": plan_queries(("loans", "en")),
            "assessor": assess_from_evidence([("hitel kamat", "hu")]),
        },
        # Round 2 extraction alone costs ~$0.30 at $1/M tokens, above the $0.30 research share.
        tokens_by_role={"extractor": [(1_000, 200), (1_000, 300_000)]},
    )

    outcome = await run(harness.brief(max_usd=Decimal("0.40")), harness.deps(model, web, price=1.0))

    assert outcome.stop is StopReason.RESOURCE_LIMIT
    assert model.count("writer") >= 1
    assert outcome.report in {ReportKind.NARRATIVE, ReportKind.PARTIAL_NARRATIVE}
    assert outcome.criteria["c1"].status is CriterionStatus.ANSWERED
    assert outcome.spend_usd >= Decimal("0.30")


# 5 ------------------------------------------------------------- writer fallback
async def test_writer_invalid_json_twice_falls_back_to_cited_rendering(harness):
    model = ScriptedModel({**default_handlers(), "writer": [invalid_json(), invalid_json()]})
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert model.count("writer") == 2  # one call plus one correction
    assert outcome.report is ReportKind.FALLBACK
    assert "50 million HUF" in outcome.report_markdown


# 6 ---------------------------------------------------------- statement salvage
async def test_invalid_statements_are_dropped_individually(harness):
    pages = {
        f"https://{PERMITTED}/p{i}": html(f"P{i}", f"Distinct fact number {i} [c1] [c2].")
        for i in range(4)
    }
    web = FakeWeb(pages=pages, results_by_language={"en": list(pages), "hu": list(pages)})
    model = ScriptedModel({**default_handlers(), "writer": write_per_evidence(invalid=2)})

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert outcome.rejected_statements == 2
    assert model.count("writer") == 1  # valid siblings accepted: no correction call
    assert outcome.report is ReportKind.NARRATIVE
    assert "Distinct fact number" in outcome.report_markdown


# 7 ---------------------------------------------------------- transport retry
async def test_rate_limit_is_retried_as_a_separate_dispatch(harness):
    model = ScriptedModel(
        {**default_handlers(), "planner": [http_error(429), plan_queries(("loans", "en"))]}
    )
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert model.count("planner") == 2
    assert outcome.dispatches == len(model.calls) + len(web.searches)
    assert outcome.stop in {StopReason.ANSWERED, StopReason.MAX_ROUNDS}
    assert outcome.report is not ReportKind.NONE


# 8 ---------------------------------------------------------- crash and resume
@pytest.mark.parametrize("crash_role", STAGE_ORDER)
async def test_resume_after_crash_repeats_no_completed_dispatch(harness, crash_role):
    run_id = uuid.uuid4()
    first = ScriptedModel(default_handlers(), crash_on=(crash_role, 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()), run_id=run_id)

    second = ScriptedModel(default_handlers())
    web = two_page_web()
    outcome = await run(harness.brief(), harness.deps(second, web), run_id=run_id)

    completed_before = STAGE_ORDER[: STAGE_ORDER.index(crash_role)]
    assert all(second.count(role) == 0 for role in completed_before), calls_by_role(second)
    if "extractor" in completed_before or crash_role == "extractor":
        assert web.searches == []  # searches finished before the crash are reused
    assert outcome.run_id == run_id
    assert outcome.stop is StopReason.ANSWERED
    assert outcome.report is ReportKind.NARRATIVE


# 9 ---------------------------------------------------------- nothing found
async def test_zero_results_stops_without_repeating_queries(harness):
    web = FakeWeb()
    model = ScriptedModel(
        {
            **default_handlers(),
            "planner": plan_queries(("loans", "en"), ("hitel", "hu")),
            "assessor": assess_from_evidence([("loans", "en"), ("hitel", "hu")]),
        }
    )

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert len(web.searches) == len(set(web.searches))
    assert outcome.stop is StopReason.NO_USEFUL_ACTION
    assert outcome.report is ReportKind.NO_EVIDENCE
    assert "loans" in outcome.report_markdown and "hitel" in outcome.report_markdown


# 10 -------------------------------------------------------- retained only
async def test_zero_rounds_reports_from_retained_knowledge_only(harness):
    await run(harness.brief(), harness.deps(ScriptedModel(default_handlers()), two_page_web()))

    model = ScriptedModel(default_handlers())
    web = FakeWeb()
    outcome = await run(harness.brief(max_rounds=0), harness.deps(model, web))

    assert web.searches == [] and web.fetches == []
    assert {r: model.count(r) for r in ("planner", "extractor", "verifier")} == {
        "planner": 0,
        "extractor": 0,
        "verifier": 0,
    }
    assert model.count("writer") >= 1
    assert outcome.rounds == 0
    assert outcome.report is ReportKind.NARRATIVE


# 11 -------------------------------------------------------- integrity
async def test_tampered_retained_material_fails_closed(harness):
    run_id = uuid.uuid4()
    first = ScriptedModel(default_handlers(), crash_on=("writer", 1))
    with pytest.raises(SimulatedCrash):
        await run(harness.brief(), harness.deps(first, two_page_web()), run_id=run_id)
    for path in harness.storage.rglob("*"):
        if path.is_file():
            path.write_bytes(path.read_bytes() + b"tampered")

    outcome = await run(
        harness.brief(), harness.deps(ScriptedModel(default_handlers()), FakeWeb()), run_id=run_id
    )

    assert outcome.stop is StopReason.INTEGRITY_FAILURE
    assert outcome.review_reason and "integrity" in outcome.review_reason.lower()
    assert outcome.report in {ReportKind.NO_EVIDENCE, ReportKind.NONE}
    assert "50 million HUF" not in outcome.report_markdown


# 12 -------------------------------------------------------- opposing only
async def test_opposing_only_evidence_never_supports_an_affirmative_statement(harness):
    model = ScriptedModel({**default_handlers(), "extractor": extract_each_passage("opposing")})
    web = two_page_web()

    outcome = await run(harness.brief(), harness.deps(model, web))

    assert all(c.status is not CriterionStatus.ANSWERED for c in outcome.criteria.values())
    assert outcome.rejected_statements >= 1
    assert outcome.report is not ReportKind.NARRATIVE
    assert "Finding 0" not in outcome.report_markdown
