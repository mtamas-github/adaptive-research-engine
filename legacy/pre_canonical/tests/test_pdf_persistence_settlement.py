from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, OperationalError
from test_acquisition import seed_native

from research_engine.acquisition_config import AcquisitionConfig, SourcePermission
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    AuditEvent,
    HumanReview,
    SourcePassage,
)
from research_engine.services.accounting import (
    execution_components,
    interrupted_components,
)
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.acquisition_recovery import recover_acquisition
from research_engine.services.acquisition_store import digest, document_text, save_document
from research_engine.services.document_text import normalize_text
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import extract_text
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine

PDF = Path(__file__).parent / "fixtures/acquisition/nul-text-equivalent.pdf"


async def test_actual_pdf_nul_reproduces_postgres_rejection_and_normalizes_before_hashes(
    database, project, settings, config
):
    raw = PDF.read_bytes()
    original, _ = document_text(raw, 100)
    assert "\x00" in original
    normalized, transform = normalize_text(original)
    assert "\x00" not in extract_text(raw)
    assert len(original) == len(normalized) and transform["replacement_count"] == 1
    engine = Engine(database, settings, config, SyntheticWorker(), None)
    permission = AcquisitionConfig(
        permissions=[
            SourcePermission(
                domain="fixture.example.org",
                full_document=True,
                permission_basis="Synthetic authored fixture",
            )
        ]
    )
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/nul.pdf",
        "Fixture\x00 title",
        raw,
        permission,
    )
    async with database.transaction() as s:
        document = await s.get(AcquisitionDocument, uuid.UUID(receipt.document_id))
        passages = list(
            await s.scalars(
                select(SourcePassage)
                .where(SourcePassage.acquisition_document_id == document.id)
                .order_by(SourcePassage.start_offset)
            )
        )
        original_document = document.original_document_id
        assert document.raw_content_hash == digest(raw)
        assert document.text_hash == digest(normalized)
        assert document.provenance["text_normalization"] == transform
        assert "".join(p.text for p in passages) == normalized
        for p in passages:
            recovered = list(p.text)
            for offset in p.provenance["replaced_nul_offsets"]:
                recovered[offset] = "\x00"
            assert digest("".join(recovered)) == p.provenance["original_extracted_passage_hash"]
            assert p.text == normalized[p.start_offset : p.end_offset]
        from research_engine.db.models import SourceDocument

        retained = await s.get(SourceDocument, original_document)
        assert engine.documents.read(project.id, retained.location, retained.content_hash) == raw
    with pytest.raises(DBAPIError) as failure:
        async with database.transaction() as s:
            s.add(
                SourcePassage(
                    project_id=project.id,
                    source_id=uuid.UUID(receipt.source_id),
                    acquisition_document_id=document.id,
                    content_hash=digest(original),
                    text=original,
                    locator="equivalent original failure",
                    start_offset=0,
                    end_offset=len(original),
                )
            )
            await s.flush()
    assert failure.value.orig.sqlstate == "22021"


async def test_document_parse_failure_isolated_but_infrastructure_and_provenance_propagate(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        acquisition = EvidenceAcquisition(engine, project.id, run.id, task.id)

        class Retriever:
            async def retrieve_document(self, url):
                from research_engine.services.retrieval import RetrievedDocument

                return RetrievedDocument(b"%PDF definitely malformed", url, [], "application/pdf")

        engine.acquisition_retriever = Retriever()
        acquisition.config.permissions = [
            SourcePermission(
                domain="fixture.example.org",
                full_document=True,
                permission_basis="Synthetic fixture",
            )
        ]
        await acquisition.acquire("https://fixture.example.org/bad.pdf", "Bad fixture")
        result = next(iter(acquisition.documents.values()))
        assert result.status == "inaccessible" and result.diagnostics["stage"] == "parsing"
        # A parser failure must not discard an original whose retention is permitted.
        async with database.transaction() as s:
            from research_engine.db.models import SourceDocument

            document = await s.get(AcquisitionDocument, uuid.UUID(result.document_id))
            original = await s.get(SourceDocument, document.original_document_id)
            assert result.raw_content_hash == digest(b"%PDF definitely malformed")
            assert (
                engine.documents.read(project.id, original.location, original.content_hash)
                == b"%PDF definitely malformed"
            )
        for error in [
            OperationalError("offline storage", {}, OSError("offline disk failure")),
            ValueError("Cached acquisition document failed provenance validation"),
        ]:
            with patch("research_engine.services.acquisition.save_document", side_effect=error):
                with pytest.raises(type(error)):
                    await acquisition.acquire(
                        "https://fixture.example.org/" + str(uuid.uuid4()), "Failure fixture"
                    )
        with patch(
            "research_engine.services.acquisition.save_document",
            side_effect=ValueError("Source exceeds download limit"),
        ):
            # A ValueError inside persistence must never be treated as a generic URL rejection.
            with pytest.raises(ValueError):
                await acquisition.acquire(
                    "https://fixture.example.org/not-a-url-failure", "Failure"
                )


async def test_local_failure_does_not_hide_dispatched_unknown_provider_cost(
    database, project, settings, config
):
    engine = Engine(database, settings, config, SyntheticWorker(), None)
    run = await engine.create_run(project.id, mode="synthetic")
    local = AgentExecution(
        project_id=project.id,
        run_id=run.id,
        operation_key="local",
        agent="acquisition_fetch",
        status="failed",
        provenance={"failure": {"dispatched": True, "error_type": "DBAPIError"}},
    )
    unknown = AgentExecution(
        project_id=project.id,
        run_id=run.id,
        operation_key="unknown",
        agent="acquisition_planner",
        status="failed",
        provider="openai",
        provenance={"dispatch_attempt": "fixture-dispatch"},
    )
    async with database.transaction() as s:
        s.add_all([local, unknown])
        await s.flush()
        s.add(
            AuditEvent(
                project_id=project.id,
                run_id=run.id,
                actor="acquisition_planner",
                event="provider_dispatch_started",
                details={
                    "execution_id": str(unknown.id),
                    "dispatch_attempt": "fixture-dispatch",
                    "dispatch_id": "unreconciled",
                    "kind": "model",
                    "provider": "openai",
                },
            )
        )
    async with database.transaction() as s:
        cost, unmeasured = await execution_components(s, local)
        assert cost.exposure == 0 and not unmeasured
        cost, unmeasured = await execution_components(s, unknown)
        assert unmeasured
        assert interrupted_components(cost, Decimal("5"), config.accounting).exposure == Decimal(
            "5"
        )


async def test_receipt_survives_local_postprocessing_failure_and_is_not_unknown(
    database, project, settings
):
    from research_engine.agents.acquisition import SearchPlan

    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        with patch.object(
            SearchPlan,
            "model_validate_json",
            side_effect=RuntimeError("local postprocessing failure"),
        ):
            with pytest.raises(RuntimeError):
                await engine.agent(
                    project.id,
                    run.id,
                    task.id,
                    "receipt-before-local-failure",
                    "acquisition_planner",
                    SearchPlan,
                    {"requirements": {}, "scope": {}, "brief": {}},
                )
        async with database.transaction() as s:
            execution = await s.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run.id, AgentExecution.agent == "acquisition_planner"
                )
            )
            cost, unknown = await execution_components(s, execution)
            assert execution.status == "failed" and not unknown and cost.token_estimated > 0
            events = list(
                await s.scalars(
                    select(AuditEvent).where(
                        AuditEvent.run_id == run.id,
                        AuditEvent.event.in_(
                            ["provider_dispatch_started", "provider_usage_received"]
                        ),
                    )
                )
            )
            assert len(events) == 2


async def test_persistence_failure_recovery_reuses_paid_receipts_and_settles_without_unknown(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        with patch(
            "research_engine.services.acquisition.save_document",
            side_effect=DBAPIError(
                "offline INSERT source_passages",
                {},
                Exception("equivalent PostgreSQL NUL text rejection"),
            ),
        ):
            await engine.invoke(run.id)
        before = await project_snapshot(database, project.id)
        assert before["tasks"][0]["status"] == "blocked"
        assert before["financial_summary"]["unreconciled_exposure"] == "0"
        assert before["financial_summary"]["contingency_allowance"] == "0"
        search_count = len(rec.searches)
        assert search_count == 1
        plan_calls = sum(m["schema"] == "SearchPlan" for m in rec.model_calls)
        result = await recover_acquisition(engine, run.id, task.id, apply=True, allow_paid=True)
        assert result["status"] == "completed" and result["paid_calls"] > 0
        assert sum(m["schema"] == "SearchPlan" for m in rec.model_calls) == plan_calls
        assert (
            len(rec.searches) == 3
        )  # the completed first search was replayed; only two new searches
        after = await project_snapshot(database, project.id)
        assert after["runs"][0]["wave"] == before["runs"][0]["wave"]
        assert after["tasks"][0]["attempt_count"] == before["tasks"][0]["attempt_count"]
        old = {u["id"]: u for u in before["usage"]}
        assert all(
            next(u for u in after["usage"] if u["id"] == key) == value for key, value in old.items()
        )
        assert after["financial_summary"]["unreconciled_exposure"] == "0"


async def test_pending_research_review_refresh_preserves_original_context(
    database, project, settings, config
):
    engine = Engine(database, settings, config, SyntheticWorker(), None)
    run = await engine.create_run(project.id, mode="synthetic")
    key = "research-only:fixture"
    async with database.transaction() as s:
        await engine._request_review(
            s,
            project.id,
            run.id,
            key,
            "Old planner error",
            {
                "research_only": True,
                "coverage": {"technical_failure": True, "gaps": ["Old planner error"]},
            },
        )
    context = {
        "research_only": True,
        "coverage": {
            "technical_failure": True,
            "failure_stage": "acquisition:fetch",
            "gaps": ["PostgreSQL U+0000 persistence failure"],
        },
    }
    async with database.transaction() as s:
        await engine._request_review(
            s, project.id, run.id, key, "Document processing failure", context
        )
    async with database.transaction() as s:
        review = await s.scalar(select(HumanReview).where(HumanReview.run_id == run.id))
        audit = await s.scalar(
            select(AuditEvent).where(
                AuditEvent.run_id == run.id, AuditEvent.event == "technical_review_refreshed"
            )
        )
        assert review.status == "pending" and review.context == context
        assert audit.details["previous_context"]["coverage"]["gaps"] == ["Old planner error"]


@pytest.mark.parametrize("path", ["settlement", "adjustment"])
async def test_recorded_investigation_receipts_use_actual_settlement_and_adjustment_paths(
    database, project, settings, config, path
):
    from test_accounting import reserved_task

    from research_engine.db.models import ResearchBudget, ResearchTask, UsageRecord
    from research_engine.services.accounting import effective_components, task_components
    from research_engine.services.budgets import BudgetManager
    from research_engine.services.reconciliation import AdjustmentProposal, adjust
    from research_engine.workers.base import WorkerResult

    recording = json.loads((PDF.parent / "persistence-failure-receipts.json").read_text())
    engine, run, task = await reserved_task(database, project, settings, config)
    async with database.transaction() as s:
        for i, row in enumerate(recording["operations"]):
            s.add(
                AgentExecution(
                    project_id=project.id,
                    run_id=run.id,
                    task_id=task.id,
                    operation_key=f"recorded-{i}",
                    agent=row["agent"],
                    status=row["status"],
                    retry_count=row["retry_count"],
                    provider=row["provider"],
                    provenance=row["metadata"],
                )
            )
    async with database.transaction() as s:
        expected = await task_components(
            s, run.id, task.id, config, failed=True, allocation=Decimal("4.997444")
        )
        assert expected.token_estimated == Decimal("0.0023503")
        assert expected.search_estimated == Decimal("0.032")
        assert expected.unreconciled == expected.contingency == 0
        if path == "settlement":
            await engine._settle(
                s,
                project.id,
                run.id,
                await s.get(ResearchTask, task.id),
                1,
                WorkerResult(
                    report="",
                    provider="evidence-first",
                    status="partial",
                    usage={"usage_complete": True, "worker_total_cost_complete": True},
                ),
            )
        else:
            await BudgetManager(s, project.id).settle(
                run.id,
                task.id,
                Decimal(10),
                Decimal(recording["original_recovery_charge"]),
                operation_key="historical-recovery",
                provider="evidence-first",
                details={"accounting": recording["original_accounting"]},
            )
    async with database.transaction() as s:
        usage = await s.scalar(select(UsageRecord).where(UsageRecord.run_id == run.id))
        original_cost, original_details = usage.cost, dict(usage.details)
        if path == "settlement":
            assert usage.cost == Decimal("0.034351")
            return
    proposal = AdjustmentProposal(
        usage_id=usage.id,
        evidence_key="recorded-receipt-audit:" + str(usage.id),
        reason="Complete recorded planner and search receipts; local PostgreSQL failure is not an unreceipted dispatch",
        components=expected,
    )
    preview = await adjust(database, proposal)
    assert preview["exposure_delta"] == "-4.963093"
    assert (await adjust(database, proposal, apply=True, approve=True))["applied"]
    assert (await adjust(database, proposal, apply=True, approve=True))["duplicate"]
    async with database.transaction() as s:
        original = await s.get(UsageRecord, usage.id)
        assert original.cost == original_cost and original.details == original_details
        components, revision = await effective_components(s, original)
        assert components.exposure == Decimal("0.034351") and revision == 1
        budgets = list(
            await s.scalars(select(ResearchBudget).where(ResearchBudget.project_id == project.id))
        )
        assert all(b.spent == Decimal("0.034351") and b.reserved == 0 for b in budgets)
