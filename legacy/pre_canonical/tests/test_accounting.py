from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from research_engine.config import load_configuration
from research_engine.db.models import (
    AccountingAdjustment,
    AgentExecution,
    ResearchBudget,
    UsageRecord,
)
from research_engine.providers.billing import BillingReadError, fetch_usage
from research_engine.providers.usage import usage_receipt, usage_summary
from research_engine.services.accounting import (
    CostComponents,
    effective_components,
    financial_summary,
    interrupted_components,
    reservation_estimate,
    search_components,
)
from research_engine.services.budgets import BudgetExhausted, BudgetManager
from research_engine.services.reconciliation import AdjustmentProposal, adjust, reconcile_generation
from research_engine.services.tasks import TaskRepository
from research_engine.workers.accounting import WorkerAccounting
from research_engine.workers.base import WorkerResult
from research_engine.workers.synthetic import SyntheticAgents, SyntheticWorker
from research_engine.workflow.engine import Engine


def test_cached_input_and_reasoning_are_charged_once():
    model = (
        load_configuration(Path("config"))
        .models["sol_high"]
        .model_copy(update={"cached_input_per_million": 0.2})
    )
    result = usage_receipt(
        {
            "input_tokens": 1000,
            "output_tokens": 500,
            "input_token_details": {"cache_read": 800},
            "output_token_details": {"reasoning": 300},
        },
        model,
    )
    assert result["estimated_cost"] == pytest.approx((200 * 2 + 800 * 0.2 + 500 * 10) / 1_000_000)
    assert result["cached_input_tokens"] == 800 and result["output_tokens"] == 500
    model.cached_input_per_million = None
    conservative = usage_receipt(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "prompt_tokens_details": {"cached_tokens": 800},
        },
        model,
    )
    assert conservative["estimated_cost"] == pytest.approx(0.007)
    assert not conservative["cache_discount_known"]


def test_receipt_identity_and_late_actual_cost_replace_estimate():
    first = {
        "provider": "openrouter",
        "generation_id": "gen-1",
        "estimated_cost": 0.2,
        "actual_cost": None,
        "input_tokens": 100,
        "usage_available": True,
    }
    later = {**first, "actual_cost": 0.15}
    result = usage_summary([first, first, later, later])
    assert result["input_tokens"] == 100 and result["actual_cost"] == 0.15
    assert result["accounted_cost"] == 0.15
    assert len(result["usage_receipts"]) == 1
    assert usage_summary([{**first, "generation_id": "gen-2"}, first])["input_tokens"] == 200


def test_missing_search_has_estimate_and_bounded_contingency():
    config = load_configuration(Path("config"), "comprehensive")
    result = search_components({}, config, missing_history=True)
    assert result.search_estimated == Decimal("0.160")
    assert result.contingency == Decimal("0.5")
    assert result.unknown_components
    tracked = search_components(
        {
            "search_usage": {
                "attempts": [{"request_id": "search-1", "provider": "tavily", "credits": 2}] * 2
            }
        },
        config,
    )
    assert tracked.search_estimated == Decimal("0.016")
    assert tracked.confirmed == 0  # credits are not a USD invoice
    assert tracked.contingency == 0
    assert not tracked.unknown_components


def test_interrupted_and_partial_receipts_keep_unknown_exposure():
    config = load_configuration(Path("config"))
    components = interrupted_components(
        CostComponents(confirmed=Decimal("0.2"), token_estimated=Decimal("0.3")),
        Decimal("4"),
        config.accounting,
    )
    assert components.confirmed == Decimal("0.2") and components.token_estimated == Decimal("0.3")
    assert components.unreconciled == Decimal("2.625") and components.contingency == Decimal(
        "0.875"
    )
    assert components.exposure == 4
    assert components.unknown_components


async def test_worker_budget_holds_are_atomic_and_failed_calls_remain_uncertain():
    model = (
        load_configuration(Path("config"))
        .models["sol_high"]
        .model_copy(
            update={
                "retries": 0,
                "input_per_million": 0,
                "max_output_tokens": 100,
                "output_per_million": 10000,
            }
        )
    )
    tracker = WorkerAccounting({"smart": model}, budget_usd=1)

    def start():
        try:
            tracker.on_llm_start(
                {}, ["fixture"], run_id=uuid.uuid4(), invocation_params={"model": model.model}
            )
            return True
        except ValueError:
            return False

    attempts = await asyncio.gather(*(asyncio.to_thread(start) for _ in range(2)))
    assert attempts.count(True) == 1
    assert sum(tracker.inflight_exposure.values()) == 1
    identifier = next(iter(tracker.inflight_exposure))
    tracker.on_llm_error(TimeoutError(), run_id=identifier)
    assert tracker.summary()["unknown_model_exposure"] == 1
    assert not tracker.summary()["usage_complete"]
    assert not start()  # unknown billed work cannot be silently retried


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


async def reserved_task(database, project, settings, config):
    config.limits.task_cost = 10
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Synthetic accounting investigation", estimated_cost=Decimal("10")
        )
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        session.add(
            ResearchBudget(
                project_id=project.id, scope="task", scope_id=task.id, limit=Decimal("10")
            )
        )
        await session.flush()
        await BudgetManager(session, project.id).reserve(run.id, task.id, Decimal("10"))
    return engine, run, task


async def test_successful_task_releases_unused_reservation_and_prices_missing_search(
    database, project, settings, config
):
    engine, run, task = await reserved_task(database, project, settings, config)
    config.research.source = "hybrid"
    config.research.max_iterations = 2
    config.research.breadth = 3
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="critic",
                agent="critic",
                status="completed",
                provider="openrouter",
                provenance={
                    "actual_cost": 0.209936,
                    "accounted_cost": 0.209936,
                    "usage_complete": True,
                },
            )
        )
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="others",
                agent="extractor",
                status="completed",
                provider="openai",
                provenance={
                    "estimated_cost": 0.0842368,
                    "accounted_cost": 0.0842368,
                    "usage_complete": True,
                },
            )
        )
    async with database.transaction() as session:
        await engine._settle(
            session,
            project.id,
            run.id,
            await TaskRepository(session, project.id).get(task.id),
            1,
            WorkerResult(
                report="unverified narrative",
                provider="openai",
                estimated_cost=0.246702,
                usage={
                    "usage_complete": True,
                    "worker_total_cost_complete": False,
                    "accounted_cost": 0.246702,
                },
            ),
        )
    async with database.transaction() as session:
        usage = await session.scalar(select(UsageRecord).where(UsageRecord.task_id == task.id))
        assert usage.cost == Decimal("1.200875")
        components, _ = await effective_components(session, usage)
        assert components.confirmed == Decimal("0.209936")
        assert components.token_estimated == Decimal("0.3309388")
        assert components.search_estimated == Decimal("0.16") and components.contingency == Decimal(
            "0.5"
        )
        budgets = list(
            await session.scalars(
                select(ResearchBudget).where(ResearchBudget.project_id == project.id)
            )
        )
        assert all(b.reserved == 0 and b.spent == Decimal("1.200875") for b in budgets)


async def test_historical_adjustments_require_approval_preserve_rows_and_are_idempotent(
    database, project, settings, config
):
    _, run, task = await reserved_task(database, project, settings, config)
    async with database.transaction() as session:
        await BudgetManager(session, project.id).settle(
            run.id,
            task.id,
            Decimal(10),
            Decimal(10),
            operation_key="old-reservation",
            provider="unknown",
        )
        await session.flush()
        usage = await session.scalar(select(UsageRecord).where(UsageRecord.task_id == task.id))
        usage_id = usage.id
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
        assert (
            len(
                list(
                    await session.scalars(
                        select(AccountingAdjustment).where(
                            AccountingAdjustment.usage_id == usage_id
                        )
                    )
                )
            )
            == 1
        )
        summary = await financial_summary(session, project.id)
        assert Decimal(summary["available_scheduling_budget"]) == Decimal("23.84")


async def test_delayed_provider_generation_replaces_estimate_once(
    database, project, settings, config
):
    _, run, task = await reserved_task(database, project, settings, config)
    receipt = {
        "provider": "openrouter",
        "generation_id": "gen-" + str(uuid.uuid4()),
        "estimated_cost": 0.2,
        "actual_cost": None,
    }
    async with database.transaction() as session:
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
        await BudgetManager(session, project.id).settle(
            run.id,
            task.id,
            Decimal(10),
            parts.exposure,
            operation_key="mixed",
            provider="openrouter",
            details={"accounting": parts.model_dump(mode="json"), "usage_receipts": [receipt]},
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


async def test_unresolved_exposure_blocks_concurrent_reservations(
    database, project, settings, config
):
    _, run, task = await reserved_task(database, project, settings, config)
    async with database.transaction() as session:
        await BudgetManager(session, project.id).settle(
            run.id, task.id, Decimal(10), Decimal(10), operation_key="uncertain", provider="unknown"
        )
        budget = await session.scalar(
            select(ResearchBudget).where(
                ResearchBudget.project_id == project.id, ResearchBudget.scope == "project"
            )
        )
        budget.limit = Decimal(11)
        others = []
        for _i in range(2):
            new, _ = await TaskRepository(session, project.id).add(
                f"Distinct concurrent accounting validation {uuid.uuid4()}"
            )
            others.append(new.id)
            session.add(
                ResearchBudget(
                    project_id=project.id, scope="task", scope_id=new.id, limit=Decimal(1)
                )
            )

    async def reserve(task_id):
        try:
            async with database.transaction() as session:
                await BudgetManager(session, project.id).reserve(run.id, task_id, Decimal(1))
            return True
        except BudgetExhausted:
            return False

    assert (await asyncio.gather(*(reserve(t) for t in others))).count(True) == 1


async def test_adaptive_reservation_scales_observed_cost_and_quality(database, project, settings):
    old = load_configuration(Path("config"), "balanced")
    engine = Engine(database, settings, old, SyntheticWorker(), SyntheticAgents())
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Historical cost sample")
        session.add(
            UsageRecord(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="historic",
                provider="openai",
                cost=10,
                cost_kind="estimated",
                details={
                    "worker_usage": {"usage_complete": True, "accounted_cost": 0.246702},
                    "agent_estimated_cost": 0.2941728,
                    "actual_known_cost": 0.209936,
                },
            )
        )
    async with database.transaction() as session:
        assert (
            await reservation_estimate(
                session,
                project.id,
                load_configuration(Path("config"), "comprehensive"),
                Decimal(10),
            )
            == 4
        )


async def test_failed_but_fully_receipted_operation_does_not_consume_full_allocation(
    database, project, settings, config
):
    from research_engine.services.accounting import task_components

    _, run, task = await reserved_task(database, project, settings, config)
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="receipted_validation_failure",
                agent="critic",
                status="failed",
                provider="openrouter",
                provenance={"actual_cost": 0.2, "usage_complete": True},
            )
        )
    async with database.transaction() as session:
        components = await task_components(
            session, run.id, task.id, config, failed=True, allocation=Decimal(10)
        )
        assert components.confirmed == Decimal("0.2") and components.exposure == Decimal("0.2")


async def test_cached_parent_operation_is_not_billed_again_on_retry(
    database, project, settings, config
):
    engine, run, task = await reserved_task(database, project, settings, config)
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="worker",
                agent="researcher",
                status="completed",
                provider="openai",
                provenance={"estimated_cost": 0.2, "usage_complete": True},
            )
        )
    result = WorkerResult(
        report="Unverified narrative",
        provider="openai",
        estimated_cost=0.2,
        usage={"usage_complete": True, "worker_total_cost_complete": True},
    )
    async with database.transaction() as session:
        await engine._settle(
            session,
            project.id,
            run.id,
            await TaskRepository(session, project.id).get(task.id),
            1,
            result,
        )
    async with database.transaction() as session:
        await BudgetManager(session, project.id).reserve(run.id, task.id, Decimal("9.8"))
        current_task = await TaskRepository(session, project.id).get(task.id)
        current_task.provenance = {**current_task.provenance, "reservation": "9.8"}
        await engine._settle(
            session,
            project.id,
            run.id,
            await TaskRepository(session, project.id).get(task.id),
            2,
            result,
        )
    async with database.transaction() as session:
        entries = list(
            await session.scalars(
                select(UsageRecord)
                .where(UsageRecord.task_id == task.id)
                .order_by(UsageRecord.created_at)
            )
        )
        assert [u.cost for u in entries] == [Decimal("0.2"), Decimal(0)]
        assert not entries[-1].details["worker_usage"]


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


async def test_tavily_delayed_credit_receipt_refines_search_estimate_once(
    database, project, settings, config
):
    from research_engine.services.reconciliation import reconcile_search_request

    _, run, task = await reserved_task(database, project, settings, config)
    request_id = "search-" + str(uuid.uuid4())
    async with database.transaction() as session:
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
        await BudgetManager(session, project.id).settle(
            run.id,
            task.id,
            Decimal(10),
            parts.exposure,
            operation_key="search",
            provider="tavily",
            details={
                "accounting": parts.model_dump(mode="json"),
                "worker_usage": {
                    "search_usage": {
                        "attempts": [
                            {"request_id": request_id, "search_depth": "advanced", "credits": None}
                        ]
                    }
                },
            },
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


async def test_failed_retrieval_keeps_complete_model_receipts_separate_from_missing_search(
    database, project, settings, config
):
    from research_engine.services.accounting import task_components
    from research_engine.workers.diagnostics import WorkerFailure

    _, run, task = await reserved_task(database, project, settings, config)
    config.research.source = "hybrid"
    config.research.max_iterations = 2
    partial = WorkerResult(
        report="Unverified partial narrative",
        estimated_cost=0.2,
        usage={"usage_complete": True, "accounted_cost": 0.2},
    )
    failure = WorkerFailure("empty_research_context", partial)
    async with database.transaction() as session:
        session.add(
            AgentExecution(
                project_id=project.id,
                run_id=run.id,
                task_id=task.id,
                operation_key="failed-worker",
                agent="researcher",
                status="failed",
                provider="openai",
                provenance=failure.usage_metadata,
            )
        )
    async with database.transaction() as session:
        parts = await task_components(
            session, run.id, task.id, config, failed=True, allocation=Decimal(10)
        )
        assert parts.token_estimated == Decimal("0.2") and parts.search_estimated == Decimal("0.16")
        assert parts.contingency == Decimal("0.5") and parts.exposure == Decimal("0.86")
