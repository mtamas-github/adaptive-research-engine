"""Durable stage ceilings layered on the existing investigation financial guards.

The enclosing Engine transaction holds the project advisory lock until the
provider-dispatch audit is inserted. Receipts replace temporary exposure; cached
operations never reach this transport boundary. Stage caps are ceilings, not
spending targets, and never supersede project/run/task safeguards.
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.config import ModelProfile
from research_engine.db.models import AuditEvent
from research_engine.services.accounting import research_task_ids
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.operation_exposure import validated_exposure_bound
from research_engine.services.tasks import TaskRepository


class StageBudgetExhausted(BudgetExhausted):
    """An undispatched stage ceiling; retrying the same transport cannot repair it."""


def reserved_coverage_calls(context: dict[str, Any]) -> int:
    required = context.get("_coverage_required_calls", 0)
    if isinstance(required, bool) or not isinstance(required, int) or required < 0:
        raise StageBudgetExhausted("Invalid required coverage reassessment count")
    if context.get("_coverage_phase") == "final" and not context.get("correction"):
        return 0
    return int(required)


class ResearchStageBudget:
    def __init__(self, policy: ResearchStagePolicy):
        self.policy = policy

    def stage_for(self, role: str, key: str, context: dict[str, Any] | None = None) -> str | None:
        if not self.policy.enabled:
            return None
        explicit = (context or {}).get("_research_stage")
        if explicit is not None:
            if explicit not in self.policy.stages:
                raise StageBudgetExhausted(f"Unknown configured research stage: {explicit}")
            return str(explicit)
        # Prefix survives operation suffixes, semantic corrections and guard
        # recovery siblings. No agent role is silently assigned to a stage.
        fields = key.split(":")
        for index, value in enumerate(fields[:-1]):
            if value == "qd":
                stage = fields[index + 1]
                if stage not in self.policy.stages:
                    raise StageBudgetExhausted(f"Unknown configured research stage: {stage}")
                return stage
        return None

    @staticmethod
    def model_ceiling(request: dict[str, Any], profile: ModelProfile) -> Decimal:
        """Reuse the Engine's standard-rate request envelope for one SDK attempt.

        Full configured output includes reasoning. A retry is a separate guarded
        dispatch rather than multiplying every successful call by its retry cap.
        The ordinary Engine preflight still reserves its complete retry envelope.
        """
        if profile.input_per_million <= 0 or profile.output_per_million <= 0:
            raise StageBudgetExhausted(
                "Research stage requires explicit nonzero standard model pricing"
            )
        try:
            input_bound = (
                len(json.dumps(request.get("context", {}), ensure_ascii=False).encode())
                + len((request.get("system_prompt") or "").encode())
                + len(json.dumps(request.get("response_schema", {})).encode())
                + 2048
            )
        except (TypeError, ValueError) as exc:
            raise StageBudgetExhausted(
                "Research stage cannot price the complete packed model request"
            ) from exc
        return (
            Decimal(input_bound) * Decimal(str(profile.input_per_million))
            + Decimal(profile.max_output_tokens) * Decimal(str(profile.output_per_million))
        ) / Decimal(1_000_000)

    async def snapshot(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        task_ids = await research_task_ids(session, run_id, task_id)
        events = list(
            await session.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.project_id == project_id,
                    AuditEvent.run_id == run_id,
                    AuditEvent.task_id.in_(task_ids)
                    if task_id is not None
                    else AuditEvent.task_id.is_(None),
                    AuditEvent.event.in_(["provider_dispatch_started", "provider_usage_received"]),
                )
                .order_by(AuditEvent.created_at, AuditEvent.id)
            )
        )
        starts = {
            event.details["dispatch_id"]: event.details
            for event in events
            if event.event == "provider_dispatch_started"
            and event.details.get("research_resources", {}).get("baseline_id")
            == self.policy.baseline_id
        }
        receipts = {
            event.details["dispatch_id"]: event.details
            for event in events
            if event.event == "provider_usage_received"
        }
        stages: dict[str, dict[str, Any]] = {
            name: {
                "model_calls": 0,
                "search_calls": 0,
                "cost": Decimal(0),
                "unreconciled_dispatches": [],
            }
            for name in self.policy.stages
        }
        for dispatch_id, detail in starts.items():
            resource = detail["research_resources"]
            stage = resource.get("stage")
            if stage not in stages:
                raise StageBudgetExhausted(
                    "Historical research stage is absent from the active resource policy"
                )
            state = stages[stage]
            if detail.get("kind") not in {"model", "search"}:
                raise StageBudgetExhausted(
                    "Historical research dispatch has an unknown billable kind"
                )
            state["model_calls" if detail["kind"] == "model" else "search_calls"] += 1
            received = receipts.get(dispatch_id, {})
            receipt = received.get("receipt", {})
            amount = None
            if detail["kind"] == "model":
                actual = receipt.get("actual_cost")
                estimated = receipt.get("estimated_cost")
                if actual is not None:
                    amount = Decimal(str(actual))
                elif receipt.get("usage_available") and estimated is not None:
                    amount = Decimal(str(estimated))
            elif receipt.get("credits") is not None and receipt.get("usd_per_credit") is not None:
                amount = Decimal(str(receipt["credits"])) * Decimal(str(receipt["usd_per_credit"]))
            if amount is None:
                state["unreconciled_dispatches"].append(dispatch_id)
                if detail["kind"] == "search":
                    amount = Decimal(str(resource["cost_ceiling"]))
                else:
                    bound = validated_exposure_bound(
                        detail.get("exposure_bound"),
                        provider=detail.get("provider", ""),
                        model=detail.get("model", ""),
                    )
                    if bound is None:
                        raise StageBudgetExhausted(
                            "Unreconciled research-stage provider dispatch has no reviewed financial bound"
                        )
                    amount = max(
                        Decimal(str(resource["cost_ceiling"])),
                        bound.unreconciled_upper_bound + bound.contingency,
                    )
            if not amount.is_finite() or amount < 0:
                raise StageBudgetExhausted("Invalid durable research-stage expenditure")
            state["cost"] += amount
        return {
            "baseline_id": self.policy.baseline_id,
            "stages": stages,
            "total_cost": sum((state["cost"] for state in stages.values()), Decimal(0)),
        }

    async def before_model(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        stage: str,
        role: str,
        key: str,
        request: dict[str, Any],
        profile: ModelProfile,
        available_usd: Decimal | float | None = None,
    ) -> dict[str, Any]:
        if not self.policy.enabled:
            return {}
        context = request.get("context", {})
        final_calls = 0
        final_cost = Decimal(0)
        if stage == "coverage" and context.get("_coverage_phase"):
            final_calls = reserved_coverage_calls(context)
            # Final evidence is larger than the empty initial context. Reserve a
            # full permitted request per question, including billed reasoning.
            input_bound = (
                profile.max_context_chars * 4
                + len((request.get("system_prompt") or "").encode())
                + len(json.dumps(request.get("response_schema", {})).encode())
                + 2048
            )
            final_cost = (
                final_calls
                * (
                    Decimal(input_bound) * Decimal(str(profile.input_per_million))
                    + Decimal(profile.max_output_tokens) * Decimal(str(profile.output_per_million))
                )
                / Decimal(1_000_000)
            )
        return await self._before(
            session,
            project_id=project_id,
            run_id=run_id,
            task_id=task_id,
            stage=stage,
            key=key,
            kind="model",
            cost=self.model_ceiling(request, profile),
            available_usd=available_usd,
            reserved_model_calls=final_calls,
            reserved_stage_cost=final_cost,
        )

    async def before_search(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        stage: str,
        key: str,
        parameters: dict[str, Any],
        usd_per_credit: Decimal | float,
        available_usd: Decimal | float | None = None,
    ) -> dict[str, Any]:
        if not self.policy.enabled:
            return {}
        rate = Decimal(str(usd_per_credit))
        if not rate.is_finite() or rate <= 0:
            raise StageBudgetExhausted("Research stage requires explicit nonzero search pricing")
        depth = parameters.get("search_depth")
        if depth not in {"basic", "advanced"}:
            raise StageBudgetExhausted("Research stage requires an explicit supported search depth")
        return await self._before(
            session,
            project_id=project_id,
            run_id=run_id,
            task_id=task_id,
            stage=stage,
            key=key,
            kind="search",
            cost=rate * (2 if depth == "advanced" else 1),
            available_usd=available_usd,
        )

    async def _before(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        task_id: uuid.UUID | None,
        stage: str,
        key: str,
        kind: str,
        cost: Decimal,
        available_usd: Decimal | float | None,
        reserved_model_calls: int = 0,
        reserved_stage_cost: Decimal = Decimal(0),
    ) -> dict[str, Any]:
        if not self.policy.enabled:
            return {}
        if stage not in self.policy.stages:
            raise StageBudgetExhausted(f"Unknown configured research stage: {stage}")
        await TaskRepository(session, project_id).project_lock()
        usage = await self.snapshot(session, project_id=project_id, run_id=run_id, task_id=task_id)
        current = usage["stages"][stage]
        limit = self.policy.stages[stage]
        calls = current["model_calls" if kind == "model" else "search_calls"]
        maximum = limit.max_model_calls if kind == "model" else limit.max_search_calls
        if calls + 1 > maximum:
            raise StageBudgetExhausted(
                f"Research stage {stage} cumulative {kind}-call ceiling reached ({calls}/{maximum})"
            )
        if calls + 1 + reserved_model_calls > maximum:
            raise StageBudgetExhausted(
                "Interim coverage stopped to preserve post-verification reassessment calls"
            )
        if current["cost"] + cost + reserved_stage_cost > limit.max_cost_usd:
            raise StageBudgetExhausted(
                f"Research stage {stage} cumulative cost ceiling cannot cover the next dispatch "
                "and protected reassessment capacity"
            )
        protected = self.policy.protected_stages
        if stage in protected:
            protected = protected[protected.index(stage) + 1 :]
        reserve = sum(
            (
                max(
                    Decimal(0),
                    self.policy.stages[name].max_cost_usd - usage["stages"][name]["cost"],
                )
                for name in protected
                if name != stage
            ),
            Decimal(0),
        )
        if available_usd is None:
            raise StageBudgetExhausted(
                "Research stage requires the native remaining investigation allocation"
            )
        available = Decimal(str(available_usd))
        if not available.is_finite() or available < 0:
            raise StageBudgetExhausted("Invalid remaining investigation allocation")
        if cost + reserve + reserved_stage_cost > available:
            raise StageBudgetExhausted(
                "Research stage stopped to preserve coverage/report completion capacity"
            )
        return {
            "baseline_id": self.policy.baseline_id,
            "stage": stage,
            "kind": kind,
            "cost_ceiling": str(cost),
            "protected_completion_reserve": str(reserve),
            "reserved_reassessment_calls": reserved_model_calls,
            "reserved_reassessment_cost": str(reserved_stage_cost),
            "model_calls_before": current["model_calls"],
            "search_calls_before": current["search_calls"],
            "cost_before": str(current["cost"]),
            "operation_key": key,
        }
