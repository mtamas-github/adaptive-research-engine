"""Financial reconciliation of recorded spending: summaries, approved revisions and
provider receipts. Historical charges are written as the retired controller left them
(usage row plus project, run and task budgets); pipeline charges as the ledger does."""

from __future__ import annotations

import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from research_engine.db.models import (
    AccountingAdjustment,
    ResearchBudget,
    ResearchRun,
    UsageRecord,
)
from research_engine.providers.billing import BillingReadError, fetch_usage
from research_engine.services.accounting import (
    CostComponents,
    effective_components,
    financial_summary,
    unique_receipts,
)
from research_engine.services.reconciliation import AdjustmentProposal, adjust, reconcile_generation
from research_engine.services.tasks import TaskRepository


def test_receipt_identity_and_late_actual_cost_replace_estimate():
    first = {"provider": "openrouter", "generation_id": "gen-1", "actual_cost": None}
    later = {**first, "actual_cost": 0.15}
    assert unique_receipts([first, first, later, later]) == [later]
    assert len(unique_receipts([{**first, "generation_id": "gen-2"}, first])) == 2
    anonymous = {"provider": "openrouter", "estimated_cost": 0.1}
    assert unique_receipts([anonymous, anonymous]) == [anonymous, anonymous]


async def test_provider_clients_permissions_delays_and_key_scoping(monkeypatch):
    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "inference-only-must-not-be-used")
    with pytest.raises(BillingReadError, match="OPENAI_ADMIN_KEY"):
        await fetch_usage("openai", start=1, end=2)
    monkeypatch.setenv("OPENAI_ADMIN_KEY", "synthetic-admin")
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-router")
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic-search")
    seen = []
    delayed = True

    def handler(request):
        seen.append(request)
        if request.url.host == "api.openai.com":
            return httpx.Response(200, json={"data": [], "has_more": False})
        if request.url.path == "/api/v1/generation":
            if delayed:
                return httpx.Response(404, json={"error": "not available yet"})
            return httpx.Response(200, json={"data": {"id": "gen-1", "total_cost": 0.12}})
        if request.url.path == "/logs":
            import json

            assert json.loads(request.content)["filter_by_api_key"] is True
            return httpx.Response(
                200,
                json={
                    "logs": [{"request_id": "search-1", "credits": 2, "query": "must not escape"}]
                },
            )
        return httpx.Response(200, json={"data": {"usage": 0.43, "label": "private-key-label"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_usage(
            "openai", start=1, end=2, project_id="proj-1", api_key_id="key-1", client=client
        )
        assert not result["automatic_task_attribution"]
        assert seen[0].url.params["api_key_ids"] == "key-1"
        with pytest.raises(BillingReadError, match="404"):
            await fetch_usage("openrouter", start=1, end=2, generation_id="gen-1", client=client)
        delayed = False
        assert (
            await fetch_usage("openrouter", start=1, end=2, generation_id="gen-1", client=client)
        )["actual_cost"] == 0.12
        aggregate = await fetch_usage("openrouter", start=1, end=2, client=client)
        assert not aggregate["automatic_task_attribution"] and "label" not in aggregate
        logs = await fetch_usage("tavily", start=1, end=2, client=client)
        assert logs["records"][0]["credits"] == 2 and "query" not in logs["records"][0]


async def historical_charge(
    database, project, components: CostComponents, *, provider: str, details=None
) -> uuid.UUID:
    """A settled charge of a retired-controller task, with its three budget rows."""
    cost = components.exposure
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            f"Synthetic accounting investigation {uuid.uuid4()}"
        )
        run = ResearchRun(
            project_id=project.id, status="completed", mode="synthetic", config_hash="0" * 64
        )
        session.add(run)
        await session.flush()
        for scope, scope_id, limit in (
            ("project", project.id, Decimal(25)),
            ("run", run.id, Decimal(25)),
            ("task", task.id, Decimal(10)),
        ):
            session.add(
                ResearchBudget(
                    project_id=project.id,
                    scope=scope,
                    scope_id=scope_id,
                    limit=limit,
                    spent=cost,
                )
            )
        usage = UsageRecord(
            project_id=project.id,
            run_id=run.id,
            task_id=task.id,
            operation_key=f"historical:{uuid.uuid4()}",
            provider=provider,
            cost=cost,
            cost_kind="estimated",
            details={**(details or {}), "accounting": components.model_dump(mode="json")},
        )
        session.add(usage)
        await session.flush()
        return usage.id


async def test_historical_adjustments_require_approval_preserve_rows_and_are_idempotent(
    database, project
):
    usage_id = await historical_charge(
        database,
        project,
        CostComponents(unreconciled=Decimal(10), unknown_components=["unreconciled"]),
        provider="unknown",
    )
    proposal = AdjustmentProposal(
        usage_id=usage_id,
        evidence_key="human:" + str(uuid.uuid4()),
        reason="Verified usage plus explicitly retained search uncertainty",
        components=CostComponents(
            confirmed=Decimal("0.2"),
            token_estimated=Decimal("0.3"),
            search_estimated=Decimal("0.16"),
            contingency=Decimal("0.5"),
            unknown_components=["search estimate"],
        ),
    )
    assert not (await adjust(database, proposal))["applied"]
    with pytest.raises(ValueError, match="approve-adjustment"):
        await adjust(database, proposal, apply=True)
    assert (await adjust(database, proposal, apply=True, approve=True))["applied"]
    assert (await adjust(database, proposal, apply=True, approve=True))["duplicate"]
    async with database.transaction() as session:
        usage = await session.get(UsageRecord, usage_id)
        assert usage.cost == 10  # original charge retained
        revised, revision = await effective_components(session, usage)
        assert revision == 1 and revised.exposure == Decimal("1.16")
        adjustments = await session.scalars(
            select(AccountingAdjustment).where(AccountingAdjustment.usage_id == usage_id)
        )
        assert len(list(adjustments)) == 1
        summary = await financial_summary(session, project.id)
        assert Decimal(summary["available_scheduling_budget"]) == Decimal("23.84")


async def test_delayed_provider_generation_replaces_estimate_once(database, project):
    receipt = {
        "provider": "openrouter",
        "generation_id": "gen-" + str(uuid.uuid4()),
        "estimated_cost": 0.2,
        "actual_cost": None,
    }
    parts = CostComponents(
        token_estimated=Decimal("0.2"),
        contingency=Decimal("0.5"),
        unknown_components=["search"],
        breakdown=[
            {
                "provider": "openrouter",
                "agent": "critic",
                "kind": "token_estimated",
                "receipt_id": receipt["generation_id"],
                "amount": "0.2",
            }
        ],
    )
    await historical_charge(
        database, project, parts, provider="openrouter", details={"usage_receipts": [receipt]}
    )
    record = {
        "provider": "openrouter",
        "scope": "generation",
        "generation_id": receipt["generation_id"],
        "actual_cost": None,
    }
    with pytest.raises(ValueError, match="delayed"):
        await reconcile_generation(database, receipt["generation_id"], record, apply=True)
    record["actual_cost"] = 0.15
    assert (await reconcile_generation(database, receipt["generation_id"], record, apply=True))[
        "applied"
    ]
    assert (await reconcile_generation(database, receipt["generation_id"], record, apply=True))[
        "duplicate"
    ]
    async with database.transaction() as session:
        summary = await financial_summary(session, project.id)
        assert Decimal(summary["confirmed_expenditure"]) == Decimal("0.15")
        assert Decimal(summary["contingency_allowance"]) == Decimal("0.5")
        assert Decimal(summary["total_exposure"]) == Decimal("0.65")


async def test_tavily_restricted_logs_fall_back_to_explicitly_unattributed_key_usage(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "fixture-key")

    def handler(request):
        if request.url.path == "/logs":
            return httpx.Response(403, json={"detail": "paid-plan required"})
        return httpx.Response(
            200, json={"key": {"usage": 23, "limit": 1000, "api_key": "do-not-record"}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_usage("tavily", start=1, end=2, client=client)
    assert result["logs_unavailable_status"] == 403 and result["key_usage"]["usage"] == 23
    assert not result["automatic_task_attribution"] and result["actual_usd"] is None
    assert "api_key" not in result["key_usage"]


async def test_tavily_delayed_credit_receipt_refines_search_estimate_once(database, project):
    from research_engine.services.reconciliation import reconcile_search_request

    request_id = "search-" + str(uuid.uuid4())
    parts = CostComponents(
        search_estimated=Decimal("0.016"),
        contingency=Decimal("0.5"),
        unknown_components=["USD credit conversion"],
        breakdown=[
            {
                "provider": "tavily",
                "agent": "researcher",
                "kind": "search_estimated",
                "amount": "0.016",
            }
        ],
    )
    attempt = {"request_id": request_id, "search_depth": "advanced", "credits": None}
    await historical_charge(
        database,
        project,
        parts,
        provider="tavily",
        details={"worker_usage": {"search_usage": {"attempts": [attempt]}}},
    )
    log = {"request_id": request_id, "endpoint": "search", "credits": 1}
    result = await reconcile_search_request(
        database, request_id, log, usd_per_credit=Decimal("0.008"), apply=True
    )
    assert result["applied"]
    assert (
        await reconcile_search_request(
            database, request_id, log, usd_per_credit=Decimal("0.008"), apply=True
        )
    )["duplicate"]
    async with database.transaction() as session:
        summary = await financial_summary(session, project.id)
        assert Decimal(summary["estimated_search_expenditure"]) == Decimal("0.008")
        assert Decimal(summary["confirmed_expenditure"]) == 0
        assert Decimal(summary["contingency_allowance"]) == Decimal("0.5")


async def test_summary_includes_pipeline_charges_alongside_historical_ones(database, project):
    """The project summary reads every usage row: pipeline settlements (reported or
    charged at the admission bound) next to historical controller charges."""
    await historical_charge(
        database, project, CostComponents(confirmed=Decimal("0.4")), provider="openrouter"
    )
    async with database.transaction() as session:
        run = ResearchRun(
            project_id=project.id, status="completed", mode="full", config_hash="1" * 64
        )
        session.add(run)
        await session.flush()
        # As the ledger settles them: reported usage, and a call charged at its
        # admission bound because its usage was never reported (interrupted).
        for key, cost, kind, details in (
            ("model:a", "0.25", "reported", {}),
            ("search:b", "0.016", "estimated", {"interrupted": True, "run_id": str(run.id)}),
        ):
            session.add(
                UsageRecord(
                    project_id=project.id,
                    run_id=run.id,
                    operation_key=key,
                    provider="openrouter" if key.startswith("model") else "tavily",
                    cost=Decimal(cost),
                    cost_kind=kind,
                    details=details,
                )
            )
    async with database.transaction() as session:
        summary = await financial_summary(session, project.id)
        project_only = await financial_summary(session, project.id, run.id)
    assert Decimal(summary["confirmed_expenditure"]) == Decimal("0.65")
    assert Decimal(summary["token_estimated_expenditure"]) == Decimal("0.016")
    assert Decimal(summary["total_exposure"]) == Decimal("0.666")
    assert Decimal(project_only["total_exposure"]) == Decimal("0.266")
    assert summary["ledger_modified"] is False and summary["paid_calls_executed"] is False
