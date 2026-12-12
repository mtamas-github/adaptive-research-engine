"""Expense components and immutable revisions; exposure is distinct from expenditure.

Read-only views of recorded spending (``financial_summary``) and the components a
reconciliation revises. Charging and admission are the pipeline ledger's job."""

from __future__ import annotations

import uuid
from decimal import ROUND_CEILING, Decimal
from typing import Any

from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.config_base import StrictModel
from research_engine.db.models import (
    AccountingAdjustment,
    AgentExecution,
    UsageRecord,
)

MONEY = Decimal("0.000001")


def unique_receipts(receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Never deduplicate distinct equal-cost calls by their token counts.
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    anonymous = []
    for receipt in receipts:
        identifier = (
            receipt.get("generation_id")
            or receipt.get("request_id")
            or receipt.get("local_callback_id")
        )
        if identifier:
            key = (str(receipt.get("provider", "")), str(identifier))
            previous = seen.get(key)
            if previous is None or (
                previous.get("actual_cost") is None and receipt.get("actual_cost") is not None
            ):
                seen[key] = receipt
        else:
            anonymous.append(receipt)
    return [*seen.values(), *anonymous]


class CostComponents(StrictModel):
    confirmed: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)
    token_estimated: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)
    search_estimated: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)
    unreconciled: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)
    contingency: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)
    unknown_components: list[str] = Field(default_factory=list)
    breakdown: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def exposure(self) -> Decimal:
        return sum(
            (
                self.confirmed,
                self.token_estimated,
                self.search_estimated,
                self.unreconciled,
                self.contingency,
            ),
            Decimal(0),
        ).quantize(MONEY, rounding=ROUND_CEILING)


def components_from_usage(
    metadata: dict[str, Any], *, provider: str = "unknown", agent: str = "unknown"
) -> CostComponents:
    if metadata.get("accounting_components") is not None:
        return CostComponents.model_validate(metadata["accounting_components"])
    receipts = unique_receipts(metadata.get("usage_receipts", []))
    actual = estimated = Decimal(0)
    breakdown = []
    if receipts:
        for receipt in receipts:
            confirmed = receipt.get("actual_cost")
            amount = Decimal(
                str(confirmed if confirmed is not None else receipt.get("estimated_cost") or 0)
            )
            if confirmed is not None:
                actual += amount
            else:
                estimated += amount
            breakdown.append(
                {
                    "provider": receipt.get("provider", provider),
                    "agent": agent,
                    "kind": "confirmed" if confirmed is not None else "token_estimated",
                    "amount": str(amount),
                    "receipt_id": receipt.get("generation_id") or receipt.get("request_id"),
                }
            )
    else:
        actual = Decimal(
            str(
                metadata.get("actual_cost")
                if metadata.get("actual_cost") is not None
                else metadata.get("actual_known_cost") or 0
            )
        )
        accounted = metadata.get("accounted_cost")
        total = Decimal(
            str(accounted if accounted is not None else metadata.get("estimated_cost") or 0)
        )
        estimated = (
            Decimal(0)
            if metadata.get("actual_cost") is not None
            else max(Decimal(0), total - actual)
        )
        for kind, amount in (("confirmed", actual), ("token_estimated", estimated)):
            if amount:
                breakdown.append(
                    {"provider": provider, "agent": agent, "kind": kind, "amount": str(amount)}
                )
    return CostComponents(confirmed=actual, token_estimated=estimated, breakdown=breakdown)


def combine(parts: list[CostComponents]) -> CostComponents:
    return CostComponents(
        **{
            key: sum((getattr(p, key) for p in parts), Decimal(0))
            for key in (
                "confirmed",
                "token_estimated",
                "search_estimated",
                "unreconciled",
                "contingency",
            )
        },
        unknown_components=sorted({s for p in parts for s in p.unknown_components}),
        breakdown=[row for p in parts for row in p.breakdown],
    )


async def effective_components(
    session: AsyncSession, usage: UsageRecord
) -> tuple[CostComponents, int]:
    available = await session.scalar(
        text("SELECT to_regclass('research.accounting_adjustments') IS NOT NULL")
    )
    adjustment = (
        await session.scalar(
            select(AccountingAdjustment)
            .where(AccountingAdjustment.usage_id == usage.id)
            .order_by(AccountingAdjustment.revision.desc())
            .limit(1)
        )
        if available
        else None
    )
    if adjustment:
        return CostComponents.model_validate(adjustment.after), adjustment.revision
    if usage.details.get("accounting"):
        return CostComponents.model_validate(usage.details["accounting"]), 0
    # Legacy charges remain fully represented until an explicitly approved revision.
    if (
        usage.details.get("conservative_allocation_charge")
        or (not usage.details and usage.cost_kind == "estimated")
        or usage.details.get("billing_unknown")
    ):
        metadata = dict(usage.details)
        if metadata.get("worker_usage") and metadata.get("agent_estimated_cost") is not None:
            metadata["accounted_cost"] = float(
                metadata["worker_usage"].get("accounted_cost") or 0
            ) + float(metadata["agent_estimated_cost"])
        known = components_from_usage(metadata, provider=usage.provider)
        if metadata.get("worker_usage") and usage.task_id:
            agents = list(
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.run_id == usage.run_id,
                        AgentExecution.task_id == usage.task_id,
                        AgentExecution.agent != "researcher",
                    )
                )
            )
            if agents:
                known = combine(
                    [
                        components_from_usage(
                            metadata["worker_usage"], provider=usage.provider, agent="researcher"
                        ),
                        *[
                            components_from_usage(
                                e.provenance, provider=e.provider or "unknown", agent=e.agent
                            )
                            for e in agents
                        ],
                    ]
                )
        return combine(
            [
                known,
                CostComponents(
                    unreconciled=max(Decimal(0), usage.cost - known.exposure),
                    unknown_components=["legacy_allocation_requires_reconciliation"],
                ),
            ]
        ), 0
    if usage.cost_kind == "reported":
        return CostComponents(confirmed=usage.cost), 0
    known = components_from_usage(
        usage.details,
        provider=usage.provider,
        agent=usage.details.get("request", {}).get("role", "unattributed"),
    )
    if known.exposure == usage.cost:
        return known, 0
    return CostComponents(token_estimated=usage.cost), 0


async def financial_summary(
    session: AsyncSession, project_id: uuid.UUID, run_id: uuid.UUID | None = None
) -> dict[str, Any]:
    from research_engine.db.models import ResearchBudget

    entries = list(
        await session.scalars(select(UsageRecord).where(UsageRecord.project_id == project_id))
    )
    rows = []
    groups: dict[str, dict[str, Decimal]] = {"provider": {}, "run": {}, "task": {}, "agent": {}}
    totals = []
    for entry in entries:
        if run_id and entry.run_id != run_id:
            continue
        components, revision = await effective_components(session, entry)
        totals.append(components)
        rows.append(
            {
                "usage_id": str(entry.id),
                "run_id": str(entry.run_id),
                "task_id": str(entry.task_id) if entry.task_id else None,
                "operation_key": entry.operation_key,
                "original_charge": str(entry.cost),
                "revision": revision,
                "components": components.model_dump(mode="json"),
                "exposure": str(components.exposure),
            }
        )
        for kind, key in (
            ("run", str(entry.run_id)),
            ("task", str(entry.task_id) if entry.task_id else "planning"),
        ):
            groups[kind][key] = groups[kind].get(key, Decimal(0)) + components.exposure
        breakdown = components.breakdown or [
            {
                "provider": entry.provider,
                "agent": "unattributed",
                "amount": str(
                    components.confirmed + components.token_estimated + components.search_estimated
                ),
            }
        ]
        for part in breakdown:
            for kind in ("provider", "agent"):
                key = str(part.get(kind) or "unknown")
                groups[kind][key] = groups[kind].get(key, Decimal(0)) + Decimal(str(part["amount"]))
        unknown_amount = components.unreconciled + components.contingency
        for kind in ("provider", "agent"):
            groups[kind]["unattributed_exposure"] = (
                groups[kind].get("unattributed_exposure", Decimal(0)) + unknown_amount
            )
    total = combine(totals)
    budgets = list(
        await session.scalars(select(ResearchBudget).where(ResearchBudget.project_id == project_id))
    )
    scope = "run" if run_id else "project"
    budget = next(
        (b for b in budgets if b.scope == scope and b.scope_id == (run_id or project_id)), None
    )
    return {
        "project_id": str(project_id),
        "run_id": str(run_id) if run_id else None,
        "approved_budget": str(budget.limit) if budget else None,
        "confirmed_expenditure": str(total.confirmed),
        "token_estimated_expenditure": str(total.token_estimated),
        "estimated_search_expenditure": str(total.search_estimated),
        "estimated_expenditure": str(total.token_estimated + total.search_estimated),
        "unreconciled_exposure": str(total.unreconciled),
        "contingency_allowance": str(total.contingency),
        "active_reservations": str(budget.reserved) if budget else None,
        "total_exposure": str(sum((Decimal(str(row["exposure"])) for row in rows), Decimal(0))),
        "available_scheduling_budget": str(budget.limit - budget.spent - budget.reserved)
        if budget
        else None,
        "legacy_original_charges": str(
            sum((e.cost for e in entries if not run_id or e.run_id == run_id), Decimal(0))
        ),
        "breakdown": {
            kind: {key: str(amount) for key, amount in values.items()}
            for kind, values in groups.items()
        },
        "entries": rows,
        "ledger_modified": False,
        "paid_calls_executed": False,
    }
