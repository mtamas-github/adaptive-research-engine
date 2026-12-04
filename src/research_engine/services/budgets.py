"""Atomic hierarchical reservations. A reservation covers a whole task attempt."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import ResearchBudget, UsageRecord


class BudgetExhausted(ValueError):
    pass


class BudgetManager:
    def __init__(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        self.session, self.project_id = session, project_id

    async def budgets(self, run_id: uuid.UUID, task_id: uuid.UUID | None) -> list[ResearchBudget]:
        rows = list(
            await self.session.scalars(
                select(ResearchBudget)
                .where(
                    ResearchBudget.project_id == self.project_id,
                    ResearchBudget.scope_id.in_([self.project_id, run_id, task_id]),
                )
                .order_by(ResearchBudget.scope, ResearchBudget.id)
                .with_for_update()
            )
        )
        if {b.scope for b in rows} != (
            {"project", "run", "task"} if task_id else {"project", "run"}
        ):
            raise ValueError("Project, run and task budgets must exist before dispatch")
        return rows

    async def reserve(self, run_id: uuid.UUID, task_id: uuid.UUID | None, amount: Decimal) -> None:
        if amount <= 0:
            raise ValueError("Reservation must be positive")
        rows = await self.budgets(run_id, task_id)
        if any(b.spent + b.reserved + amount > b.limit for b in rows):
            raise BudgetExhausted("Allocated budget exhausted")
        for budget in rows:
            budget.reserved += amount

    async def settle(
        self,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        reserved: Decimal,
        cost: Decimal,
        *,
        operation_key: str,
        provider: str,
        model: str | None = None,
        cost_kind: str = "estimated",
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        from research_engine.services.accounting import CostComponents

        data = dict(details or {})
        if "accounting" not in data:
            # Legacy callers remain safe: uncertainty is exposure, not expenditure.
            if data.get("conservative_allocation_charge") or provider == "unknown":
                components = CostComponents(
                    unreconciled=cost, unknown_components=["unreconciled_legacy_caller"]
                )
            else:
                from research_engine.services.accounting import components_from_usage

                components = components_from_usage(data, provider=provider)
                if components.exposure == 0 and cost:
                    components = (
                        CostComponents(confirmed=cost)
                        if cost_kind == "reported"
                        else CostComponents(token_estimated=cost)
                    )
            data["accounting"] = components.model_dump(mode="json")
        components = CostComponents.model_validate(data["accounting"])
        if cost.quantize(Decimal("0.000001")) != components.exposure:
            cost = components.exposure
        if cost < 0:
            raise ValueError("Cost cannot be negative")
        rows = await self.budgets(run_id, task_id)
        existing = await self.session.scalar(
            select(UsageRecord.id).where(
                UsageRecord.run_id == run_id, UsageRecord.operation_key == operation_key
            )
        )
        if existing:
            return
        for budget in rows:
            if budget.reserved < reserved:
                raise ValueError("Reservation accounting mismatch")
            budget.reserved -= reserved
            budget.spent += cost
        self.session.add(
            UsageRecord(
                project_id=self.project_id,
                run_id=run_id,
                task_id=task_id,
                operation_key=operation_key,
                provider=provider,
                model=model,
                cost=cost,
                cost_kind=cost_kind,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                details=data,
            )
        )

    async def book(
        self,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        reserved: Decimal,
        spent: Decimal,
        *,
        operation_key: str,
        details: dict[str, Any],
    ) -> None:
        """Release a reservation and book spend already recorded in usage rows.

        The closing usage row costs nothing, so usage totals count each dispatch
        once; it is the idempotency key, so booking twice changes nothing.
        """
        from research_engine.services.accounting import CostComponents

        if spent < 0:
            raise ValueError("Spend cannot be negative")
        rows = await self.budgets(run_id, task_id)
        if await self.session.scalar(
            select(UsageRecord.id).where(
                UsageRecord.run_id == run_id, UsageRecord.operation_key == operation_key
            )
        ):
            return
        for budget in rows:
            if budget.reserved < reserved:
                raise ValueError("Reservation accounting mismatch")
            budget.reserved -= reserved
            budget.spent += spent
        self.session.add(
            UsageRecord(
                project_id=self.project_id,
                run_id=run_id,
                task_id=task_id,
                operation_key=operation_key,
                provider="pipeline",
                cost=Decimal(0),
                cost_kind="reported",
                details={**details, "accounting": CostComponents().model_dump(mode="json")},
            )
        )
