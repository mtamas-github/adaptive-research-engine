"""Preview-first auditable revisions. Original usage rows are immutable."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text

from research_engine.config_base import StrictModel
from research_engine.db.models import (
    AccountingAdjustment,
    AuditEvent,
    ResearchBudget,
    ResearchRun,
    UsageRecord,
)
from research_engine.db.session import Database
from research_engine.services.accounting import (
    CostComponents,
    effective_components,
    unique_receipts,
)
from research_engine.services.tasks import TaskRepository


class AdjustmentProposal(StrictModel):
    usage_id: uuid.UUID
    expected_revision: int = 0
    evidence_key: str
    reason: str
    components: CostComponents
    method: str = "human"


async def adjust(
    database: Database,
    proposal: AdjustmentProposal,
    *,
    apply: bool = False,
    approve: bool = False,
    provider_verified: bool = False,
) -> dict[str, Any]:
    if not proposal.reason.strip() or not proposal.evidence_key.strip():
        raise ValueError("A reason and unique evidence key are required")
    if proposal.method != "human" and not (proposal.method == "provider" and provider_verified):
        raise ValueError(
            "Imported adjustments require human approval; provider matching uses the dedicated verifier"
        )
    async with database.transaction() as session:
        usage = await session.get(UsageRecord, proposal.usage_id)
        if usage is None:
            raise ValueError("Unknown usage record")
        await TaskRepository(session, usage.project_id).project_lock()
        current, revision = await effective_components(session, usage)
        available = await session.scalar(
            text("SELECT to_regclass('research.accounting_adjustments') IS NOT NULL")
        )
        existing = (
            await session.scalar(
                select(AccountingAdjustment).where(
                    AccountingAdjustment.evidence_key == proposal.evidence_key
                )
            )
            if available
            else None
        )
        if existing:
            if existing.usage_id != usage.id or existing.after != proposal.components.model_dump(
                mode="json"
            ):
                raise ValueError("Evidence key already consumed by a different adjustment")
            return {"applied": False, "duplicate": True, "revision": existing.revision}
        if proposal.expected_revision != revision:
            raise ValueError(
                "Stale reconciliation revision; preview the latest ledger before applying"
            )
        delta = proposal.components.exposure - current.exposure
        summary = {
            "usage_id": str(usage.id),
            "original_ledger_charge": str(usage.cost),
            "before": current.model_dump(mode="json"),
            "after": proposal.components.model_dump(mode="json"),
            "exposure_delta": str(delta),
            "paid_calls_executed": False,
            "applied": False,
            "next_revision": revision + 1,
        }
        if not apply:
            return summary
        if not available:
            raise ValueError(
                "Accounting migration required before applying adjustments; preview remains read-only"
            )
        if not approve and not provider_verified:
            raise ValueError(
                "Applying a reconciliation requires --approve-adjustment; preview alone changes nothing"
            )
        run = await session.get(ResearchRun, usage.run_id)
        assert run
        if run.active_started_at is not None:
            raise ValueError("Do not reconcile while a driver is active")
        budgets = await historical_budgets(session, usage)
        if any(b.spent + delta < Decimal(0) for b in budgets):
            raise ValueError(
                "Adjustment would make exposure negative; inspect historical accounting"
            )
        for budget in budgets:
            budget.spent += delta
        session.add(
            AccountingAdjustment(
                project_id=usage.project_id,
                usage_id=usage.id,
                revision=revision + 1,
                evidence_key=proposal.evidence_key,
                actor="provider_reconciler" if provider_verified else "human",
                reason=proposal.reason,
                method=proposal.method,
                before=current.model_dump(mode="json"),
                after=proposal.components.model_dump(mode="json"),
            )
        )
        session.add(
            AuditEvent(
                project_id=usage.project_id,
                run_id=usage.run_id,
                task_id=usage.task_id,
                actor="human",
                event="accounting_reconciled",
                details={
                    **summary,
                    "reason": proposal.reason,
                    "evidence_key": proposal.evidence_key,
                },
            )
        )
        return {**summary, "applied": True}


async def historical_budgets(session: Any, usage: UsageRecord) -> list[ResearchBudget]:
    """The project, run and task budget rows a historical charge was reserved against;
    an adjustment moves their ``spent`` with it."""
    rows = list(
        await session.scalars(
            select(ResearchBudget)
            .where(
                ResearchBudget.project_id == usage.project_id,
                ResearchBudget.scope_id.in_([usage.project_id, usage.run_id, usage.task_id]),
            )
            .order_by(ResearchBudget.scope, ResearchBudget.id)
            .with_for_update()
        )
    )
    if {b.scope for b in rows} != (
        {"project", "run", "task"} if usage.task_id else {"project", "run"}
    ):
        raise ValueError("Project, run and task budgets must exist before dispatch")
    return rows


def stored_receipts(usage: UsageRecord) -> list[dict[str, Any]]:
    receipts = [
        *usage.details.get("usage_receipts", []),
        *usage.details.get("worker_usage", {}).get("usage_receipts", []),
    ]
    for operation in usage.details.get("operation_receipts", []):
        receipts.extend(operation.get("receipts", []))
    return unique_receipts(receipts)


async def reconcile_generation(
    database: Database, generation_id: str, record: dict[str, Any], *, apply: bool = False
) -> dict[str, Any]:
    """Only authenticated provider metadata, fetched by the dedicated CLI path, is accepted.

    The caller never imports dashboard aggregates here. One generation must match
    one ledger owner; it replaces its component instead of adding a second charge.
    """
    if (
        record.get("provider") != "openrouter"
        or record.get("scope") != "generation"
        or record.get("generation_id") != generation_id
        or record.get("actual_cost") is None
    ):
        raise ValueError(
            "A final matching OpenRouter generation receipt is required; reporting may be delayed"
        )
    actual = Decimal(str(record["actual_cost"]))
    if not actual.is_finite() or actual < 0:
        raise ValueError("Invalid provider cost")
    async with database.transaction() as session:
        candidates = list(await session.scalars(select(UsageRecord)))
        matched = [
            (u, r)
            for u in candidates
            for r in stored_receipts(u)
            if r.get("provider") == "openrouter" and r.get("generation_id") == generation_id
        ]
        if len(matched) != 1:
            raise ValueError(
                "Generation must match exactly one persisted receipt owner; manual reviewed attribution required"
            )
        usage, receipt = matched[0]
        current, revision = await effective_components(session, usage)
        updated = current.model_copy(deep=True)
        old_actual = receipt.get("actual_cost")
        estimate = Decimal(str(receipt.get("estimated_cost") or 0))
        if old_actual is not None:
            previous = Decimal(str(old_actual))
            # A repeated final receipt needs no adjustment; changed provider totals
            # require human review rather than replaying against an old component.
            if actual != previous:
                raise ValueError(
                    "Provider revised an already-final charge; submit a reviewed adjustment"
                )
            return {"duplicate": True, "applied": False, "actual_cost": str(actual)}
        for part in current.breakdown:
            if part.get("receipt_id") == generation_id and part.get("kind") == "confirmed":
                if actual != Decimal(str(part["amount"])):
                    raise ValueError(
                        "Provider revised a reconciled charge; explicit reviewed adjustment required"
                    )
                return {"duplicate": True, "applied": False, "actual_cost": part["amount"]}
        if updated.token_estimated < estimate:
            raise ValueError(
                "Receipt estimate no longer present in effective ledger; review prior adjustments"
            )
        updated.token_estimated -= estimate
        updated.confirmed += actual
        updated.breakdown = [p for p in updated.breakdown if p.get("receipt_id") != generation_id]
        updated.breakdown.append(
            {
                "provider": "openrouter",
                "agent": "reconciled_generation",
                "receipt_id": generation_id,
                "kind": "confirmed",
                "amount": str(actual),
            }
        )
        proposal = AdjustmentProposal(
            usage_id=usage.id,
            expected_revision=revision,
            evidence_key="openrouter:generation:" + generation_id,
            reason="Exact provider generation cost replaces the existing token estimate; other costs and exposure unchanged",
            components=updated,
            method="provider",
        )
    return await adjust(database, proposal, apply=apply, provider_verified=True)


async def reconcile_search_request(
    database: Database,
    request_id: str,
    log: dict[str, Any],
    *,
    usd_per_credit: Decimal,
    apply: bool = False,
) -> dict[str, Any]:
    """A matched Tavily credit receipt refines an estimate; it is never a USD invoice."""
    if (
        log.get("request_id") != request_id
        or log.get("endpoint") != "search"
        or log.get("credits") is None
    ):
        raise ValueError("A matching Tavily search credit receipt is required")
    credits = Decimal(str(log["credits"]))
    if (
        not credits.is_finite()
        or credits < 0
        or not usd_per_credit.is_finite()
        or usd_per_credit <= 0
    ):
        raise ValueError("Invalid Tavily credit receipt or conversion rate")
    async with database.transaction() as session:
        evidence_key = "tavily:search:" + request_id
        existing = await session.scalar(
            select(AccountingAdjustment).where(AccountingAdjustment.evidence_key == evidence_key)
        )
        if existing:
            return {"duplicate": True, "applied": False, "revision": existing.revision}
        candidates = list(await session.scalars(select(UsageRecord)))
        matches: list[tuple[UsageRecord, dict[str, Any]]] = []
        for usage in candidates:
            attempts = (
                usage.details.get("worker_usage", {}).get("search_usage", {}).get("attempts", [])
            )
            matches.extend(
                (usage, attempt) for attempt in attempts if attempt.get("request_id") == request_id
            )
        if len(matches) != 1:
            raise ValueError(
                "Tavily request must match exactly one ledger owner; do not allocate aggregate credits automatically"
            )
        usage, attempt = matches[0]
        current, revision = await effective_components(session, usage)
        old_credits = (
            Decimal(str(attempt["credits"]))
            if attempt.get("credits") is not None
            else Decimal(2 if attempt.get("search_depth") == "advanced" else 1)
        )
        old_cost = old_credits * usd_per_credit
        if current.search_estimated < old_cost:
            raise ValueError("Search estimate absent or already replaced; manual review required")
        updated = current.model_copy(deep=True)
        updated.search_estimated += (credits - old_credits) * usd_per_credit
        updated.breakdown = [r for r in updated.breakdown if r.get("kind") != "search_estimated"]
        updated.breakdown.append(
            {
                "provider": "tavily",
                "agent": "researcher",
                "kind": "search_estimated",
                "amount": str(updated.search_estimated),
            }
        )
        proposal = AdjustmentProposal(
            usage_id=usage.id,
            expected_revision=revision,
            evidence_key=evidence_key,
            reason=f"Exact Tavily request credit consumption ({credits}) replaces its credit estimate at configured standard USD/credit; USD expense remains estimated and contingency retained",
            components=updated,
            method="provider",
        )
    return await adjust(database, proposal, apply=apply, provider_verified=True)
