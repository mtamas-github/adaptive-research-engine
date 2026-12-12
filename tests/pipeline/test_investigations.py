"""P1: persistent investigation identity, lifecycle, derived coverage, adoption of
historical runs, and the report / summary / dossier layout.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from pipeline_fakes import ScriptedModel
from pipeline_harness import PHASE_3, handlers, two_page_web
from sqlalchemy import select

from research_engine.db.models import ResearchRun, ResearchTask
from research_engine.pipeline.brief import (
    Adoption,
    Brief,
    ChildCriterion,
    ChildSpec,
    Criterion,
    Limits,
    Mode,
    ParentRef,
    Programme,
    SourcePolicy,
)
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.investigations import (
    derive_coverage,
    investigation_key,
    programme_key,
)
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import (
    NOT_ASSESSED,
    CriterionState,
    CriterionStatus,
)

INTEGRATION = PHASE_3[0]


# --------------------------------------------------------------------------- identity


def _plain_brief() -> Brief:
    return Brief(
        project_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        question="Q?",
        criteria=(Criterion("c1", "A"), Criterion("c2", "B")),
        required_languages=("en", "hu"),
        jurisdiction="Hungary",
        source_policy=SourcePolicy(
            permitted_hosts=frozenset({"a.example"}), denied_hosts=frozenset({"b.example"})
        ),
        limits=Limits(max_usd=Decimal("2"), max_active_seconds=600),
        mode=Mode.FULL,
    )


def test_simple_and_follow_up_fingerprints_are_unchanged_by_programme_support():
    # Recorded at a72553f, before programmes existed.
    brief = _plain_brief()
    assert brief.fingerprint() == (
        "44183366dc758dce54a8d6fce9576c8b58daa18665cc04da66600c2dcd6993a1"
    )
    follow = replace(
        brief,
        criteria=(Criterion("f1", "C", ("k" * 64,)),),
        parent=ParentRef(uuid.UUID(int=5), "x" * 64),
    )
    assert follow.fingerprint() == (
        "d3c8aa1ba50d20466b8b05535f0fce9f3c98bbc344285f5fcf626eb97dcf1e36"
    )
    assert replace(brief, programme=Programme()).fingerprint() != brief.fingerprint()


def test_identity_includes_scope_and_role_but_not_limits():
    brief = replace(_plain_brief(), programme=Programme())
    same = replace(brief, limits=replace(brief.limits, max_usd=Decimal("9")))
    other_place = replace(brief, jurisdiction="Austria")
    other_language = replace(brief, required_languages=("en",))
    assert programme_key(same) == programme_key(brief)
    assert programme_key(other_place) != programme_key(brief)
    assert programme_key(other_language) != programme_key(brief)
    keys = [criterion_key(c) for c in brief.criteria]
    as_child = investigation_key(
        role="child",
        parent=uuid.UUID(int=1),
        question=brief.question,
        criterion_keys=keys,
        jurisdiction=brief.jurisdiction,
        languages=brief.required_languages,
    )
    assert as_child != programme_key(brief)
    assert programme_key(brief) not in keys
    assert len(programme_key(brief)) == 64  # fits the existing canonical_key column


def test_programme_validation():
    spec = ChildSpec("k", "Child?", (ChildCriterion("k1", "x", ("c1",)),), takes_over=("c1",))
    with pytest.raises(ConfigError, match="taken over"):
        replace(_plain_brief(), programme=Programme(children=(spec, replace(spec, key="j"))))
    bad = ChildSpec("k", "Child?", (ChildCriterion("k1", "x", ("c9",)),))
    with pytest.raises(ConfigError, match="unknown criteria"):
        replace(_plain_brief(), programme=Programme(children=(bad,)))
    with pytest.raises(ConfigError, match="decomposition: propose"):
        Programme(max_proposals=2)


# --------------------------------------------------------------------------- coverage


def _state(status: CriterionStatus, **kw) -> CriterionState:
    return CriterionState("c", status, kw.pop("answer", "a"), **kw)


def test_derived_coverage():
    answered = _state(CriterionStatus.ANSWERED)
    partial = _state(CriterionStatus.PARTIAL)
    exhausted = _state(CriterionStatus.PARTIAL, search_value="none")
    assert derive_coverage({}) == "not_assessed"
    assert derive_coverage({"a": _state(CriterionStatus.UNANSWERED, answer=NOT_ASSESSED)}) == (
        "not_assessed"
    )
    assert derive_coverage({"a": answered}) == "sufficient"
    assert derive_coverage({"a": answered}, children_active=True) == "partial"
    assert derive_coverage({"a": answered, "b": exhausted}) == "exhausted"
    assert derive_coverage({"a": answered, "b": partial}) == "partial"
    assert derive_coverage({"a": replace(answered, stale=True)}) == "partial"


# --------------------------------------------------------------------------- lifecycle


def programme_brief(harness, **programme) -> Brief:
    return replace(harness.brief(max_rounds=1), programme=Programme(**programme))


async def _task(harness, brief: Brief) -> ResearchTask:
    async with harness.database.transaction() as session:
        task = await session.scalar(
            select(ResearchTask).where(ResearchTask.canonical_key == programme_key(brief))
        )
        assert task is not None
        return task


@INTEGRATION
async def test_a_programme_is_one_task_across_executions(harness, tmp_path):
    brief = programme_brief(harness)
    deps = replace(harness.deps(ScriptedModel(handlers()), two_page_web()), artifact_dir=tmp_path)

    first = await run(brief, deps)
    second = await run(replace(brief, limits=replace(brief.limits, max_usd=Decimal("3"))), deps)

    task = await _task(harness, brief)
    assert task.status == "pending" and task.attempt_count == 2
    runs = [e["run_id"] for e in task.provenance["executions"]]
    assert runs == [str(first.run_id), str(second.run_id)]
    assert task.provenance["executions"][1]["coverage"] == second.coverage
    assert task.provenance["executions"][0]["stop"] == first.stop.value
    assert task.provenance["coverage"] == second.coverage
    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, second.run_id)
        assert row is not None and row.settings["investigation_task"] == str(task.id)


@INTEGRATION
async def test_a_person_must_act_before_a_closed_or_blocked_programme_runs_again(harness):
    brief = programme_brief(harness)
    deps = harness.deps(ScriptedModel(handlers()), two_page_web())
    await run(brief, deps)
    for status in ("completed", "blocked", "deferred", "cancelled"):
        async with harness.database.transaction() as session:
            task = await session.scalar(
                select(ResearchTask).where(ResearchTask.canonical_key == programme_key(brief))
            )
            task.status = status
        with pytest.raises(ConfigError, match=status):
            await run(brief, deps)


@INTEGRATION
async def test_a_simple_brief_creates_no_investigation(harness):
    await run(harness.brief(max_rounds=1), harness.deps(ScriptedModel(handlers()), two_page_web()))
    async with harness.database.transaction() as session:
        kinds = [
            t.provenance.get("kind")
            for t in await session.scalars(
                select(ResearchTask).where(ResearchTask.project_id == harness.project.id)
            )
        ]
    assert "investigation" not in kinds


@INTEGRATION
async def test_static_children_get_one_authorisation_each(harness):
    spec = ChildSpec(
        "names",
        "Which named lenders?",
        (ChildCriterion("k1", "Named lenders", ("c1",)),),
        max_usd=Decimal("0.5"),
    )
    brief = programme_brief(harness, children=(spec,))
    deps = harness.deps(ScriptedModel(handlers()), two_page_web())
    await run(brief, deps)
    await run(brief, deps)  # a second execution does not add another authorisation
    programme = await _task(harness, brief)
    async with harness.database.transaction() as session:
        kids = list(
            await session.scalars(
                select(ResearchTask).where(ResearchTask.parent_id == programme.id)
            )
        )
    assert len(kids) == 1 and kids[0].depth == 1
    authorisations = kids[0].provenance["authorisations"]
    assert len(authorisations) == 1 and authorisations[0]["run_id"]  # consumed once (P2)
    assert kids[0].provenance["contributes_to"] == [criterion_key(brief.criteria[0])]


# --------------------------------------------------------------------------- adoption


@INTEGRATION
async def test_adopted_runs_are_recorded_without_rewriting_them(harness):
    old_brief = harness.brief(max_rounds=1)
    old = await run(old_brief, harness.deps(ScriptedModel(handlers()), two_page_web()))
    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, old.run_id)
        assert row is not None
        before = (row.status, row.stop_reason, dict(row.settings), row.updated_at)

    adoption = Adoption(
        run_id=old.run_id,
        fingerprint=old_brief.fingerprint(),
        role="child",
        question="An earlier follow-up?",
        criteria=(Criterion("f1", "Earlier criterion", (criterion_key(old_brief.criteria[0]),)),),
        jurisdiction=old_brief.jurisdiction,
        languages=old_brief.required_languages,
    )
    brief = programme_brief(harness, adopt=(adoption, replace(adoption, role="programme")))
    await run(brief, harness.deps(ScriptedModel(handlers()), two_page_web()))

    async with harness.database.transaction() as session:
        row = await session.get(ResearchRun, old.run_id)
        assert row is not None
        assert (row.status, row.stop_reason, dict(row.settings), row.updated_at) == before
    programme = await _task(harness, brief)
    assert {"run_id": str(old.run_id), "as": "child"} in programme.provenance["adopted"]
    assert any(e.get("adopted") for e in programme.provenance["executions"])
    async with harness.database.transaction() as session:
        child = await session.scalar(
            select(ResearchTask).where(ResearchTask.parent_id == programme.id)
        )
    assert child is not None and child.provenance["authorisations"] == []
    assert child.provenance["executions"][0]["run_id"] == str(old.run_id)


@INTEGRATION
async def test_adoption_refuses_a_run_with_a_different_brief(harness):
    old = await run(
        harness.brief(max_rounds=1), harness.deps(ScriptedModel(handlers()), two_page_web())
    )
    wrong = Adoption(old.run_id, "0" * 64, "programme", "Q", (Criterion("c1", "x"),), None, ())
    with pytest.raises(ConfigError, match="different brief"):
        await run(
            programme_brief(harness, adopt=(wrong,)),
            harness.deps(ScriptedModel(handlers()), two_page_web()),
        )


# --------------------------------------------------------------------------- reporting


@INTEGRATION
async def test_report_summary_and_dossier_are_separate(harness, tmp_path: Path):
    deps = replace(harness.deps(ScriptedModel(handlers()), two_page_web()), artifact_dir=tmp_path)
    outcome = await run(harness.brief(max_rounds=1), deps)

    report = outcome.report_markdown
    assert report.index("## Executive summary") < report.index("## Sources")
    assert "Coverage:" in report
    assert "Research stopped" not in report and "## Searches" not in report
    assert "## Work left" not in report
    assert "Research stopped" in outcome.dossier_markdown
    assert "## Searches" in outcome.dossier_markdown
    assert outcome.summary_markdown.startswith(f"# {harness.brief().question}")
    assert "## Findings" not in outcome.summary_markdown
    folder = tmp_path / "pipeline"
    assert (folder / f"{outcome.run_id}.md").read_text() == report
    assert (folder / f"{outcome.run_id}.summary.md").exists()
    assert (folder / f"{outcome.run_id}.dossier.md").exists()
