"""Real export/controller/report calls share validated continuation evidence scope."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from test_acquisition_controller import controller as controller
from test_retained_continuation_processing import continuation as continuation

from research_engine.agents.evidence import (
    ClaimChoice,
    ExtractionChoices,
    PassageOutcome,
    ReferenceChoice,
)
from research_engine.config import Settings
from research_engine.db.models import Claim, Evidence, ResearchRun, SourcePassage
from research_engine.services import evidence
from research_engine.services.reporting import project_snapshot
from research_engine.services.research_exports import export_research_run
from research_engine.services.tasks import TaskRepository


@pytest.fixture
async def report_continuation(continuation):
    c, source, selected, _, _, brief, pc = continuation
    await c.load_inputs(brief, [], pc)
    await c.restore()
    passage = selected[0]
    await evidence._persist_choices(
        c,
        ExtractionChoices(
            claims=[
                ClaimChoice(
                    text="SIMULATED current fixture statement, not a real research finding",
                    kind="direct",
                    requirement_ids=["req-1"],
                    applicable_jurisdictions=["Fixture"],
                    legal_origin=None,
                    time_period="2025",
                    units=None,
                    denominator=None,
                    references=[ReferenceChoice(passage_id=str(passage.id), stance="supporting")],
                )
            ],
            passages=[
                PassageOutcome(
                    passage_id=str(passage.id),
                    languages=["hu"],
                    material=True,
                    status="complete",
                    rationale="SIMULATED processing result for an authored fixture",
                )
            ],
            overflow=False,
            unresolved_questions=[],
        ),
        {str(passage.id): passage},
    )
    async with c.engine.db.transaction() as session:
        old = await session.scalar(
            select(Evidence)
            .join(Claim, Evidence.claim_id == Claim.id)
            .where(Claim.task_id == source.task_id, Evidence.verification_status == "verified")
        )
        new = await session.scalar(
            select(Evidence)
            .join(Claim, Evidence.claim_id == Claim.id)
            .where(Claim.task_id == c.task_id)
        )
        new.verification_status = "verified"
        new.provenance = {**new.provenance, "verification_processing": "completed"}
        for link in (old, new):
            claim = await session.get(Claim, link.claim_id)
            claim.status = "supported"
        run = await session.get(ResearchRun, c.run_id)
        run.settings = c.engine.config.model_dump(mode="json")
        run.config_hash = c.config_hash
        run.provenance = {**run.provenance, "scope_task_ids": [str(c.task_id)]}
        identifiers = [str(old.id), str(new.id)]
        old_passage_id = old.passage_id
    coverage = {
        "complete": False,
        "stop_reason": "requirements_unresolved",
        "requirements": [
            {
                "requirement_id": "req-1",
                "state": "partial",
                "satisfied": False,
                "provisional_answer": "SIMULATED factual answer cites both historical and current original support; the remaining scope is unresolved.",
                "supporting_evidence_ids": identifiers,
                "gaps": [],
                "limitations": ["Authored fictional fixture; never a real research finding."],
            }
        ],
    }
    await c.checkpoint(
        "acquisition_outcome", {"report": "# Saved fixture report", "coverage": coverage}
    )
    settings = Settings(
        database_url=c.engine.db.engine.url.render_as_string(hide_password=False),
        artifact_dir=c.engine.artifacts.root,
        storage_dir=c.engine.documents.root,
    )
    return c, settings, identifiers, old_passage_id, coverage


async def test_native_export_restores_historical_and_current_support_without_operations(
    report_continuation, tmp_path
):
    c, settings, identifiers, _, _ = report_continuation
    before = await project_snapshot(c.engine.db, c.project_id)
    root = Path(await export_research_run(c.engine.db, settings, c.run_id, tmp_path / "export"))
    report = (root / "research/research-report.md").read_text()
    assert all(f"[E:{identifier}]" in report for identifier in identifiers)
    assert "SIMULATED factual answer" in report and "remaining scope is unresolved" in report
    generation = json.loads((root / "technical/report-generation.json").read_text())
    assert any(row.get("provider_calls") == 0 for row in generation)
    assert await project_snapshot(c.engine.db, c.project_id) == before


@pytest.mark.parametrize("rejection", ["unrelated", "unverified", "opposing", "withheld"])
async def test_native_export_still_rejects_inadmissible_references(
    report_continuation, tmp_path, rejection
):
    c, settings, identifiers, old_passage_id, coverage = report_continuation
    rejected_id = identifiers[0]
    async with c.engine.db.transaction() as session:
        old = await session.get(Evidence, rejected_id)
        if rejection == "unrelated":
            unrelated, _ = await TaskRepository(session, c.project_id).add(
                "Unrelated fixture investigation outside the continuation lineage"
            )
            claim = Claim(
                project_id=c.project_id, task_id=unrelated.id, text="UNRELATED fixture claim"
            )
            session.add(claim)
            await session.flush()
            link = Evidence(
                project_id=c.project_id,
                claim_id=claim.id,
                source_id=old.source_id,
                passage_id=old.passage_id,
                excerpt=old.excerpt,
                locator=old.locator,
                verification_status="verified",
                provenance=dict(old.provenance),
            )
            session.add(link)
            await session.flush()
            rejected_id = str(link.id)
        elif rejection == "unverified":
            old.verification_status = "unsupported"
        elif rejection == "opposing":
            old.stance = "opposing"
        else:
            passage = await session.get(SourcePassage, old_passage_id)
            passage.text = None
    if rejection == "unrelated":
        coverage["requirements"][0]["supporting_evidence_ids"] = [rejected_id]
        await c.checkpoint(
            "acquisition_outcome",
            {"report": "# Saved invalid-reference fixture", "coverage": coverage},
        )
    before = await project_snapshot(c.engine.db, c.project_id)
    with pytest.raises(ValueError) as caught:
        await export_research_run(c.engine.db, settings, c.run_id, tmp_path / "rejected")
    if rejection == "withheld":
        assert "Withheld or altered evidence" in str(caught.value)
    else:
        assert "Report support" in str(caught.value) and rejected_id in str(caught.value)
    assert await project_snapshot(c.engine.db, c.project_id) == before
