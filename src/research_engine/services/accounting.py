"""Expense components and immutable revisions; exposure is distinct from expenditure."""

from __future__ import annotations

import uuid
from decimal import ROUND_CEILING, Decimal
from typing import Any

from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.config import AccountingPolicy, Configuration
from research_engine.config_base import StrictModel
from research_engine.db.models import (
    AccountingAdjustment,
    AgentExecution,
    AuditEvent,
    ResearchRun,
    ResearchTask,
    UsageRecord,
)
from research_engine.providers.usage import unique_receipts
from research_engine.services.operation_exposure import validated_exposure_bound

MONEY = Decimal("0.000001")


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


def scoped_configuration(config: Configuration, project_policy: dict[str, Any]) -> Configuration:
    result = config.model_copy(deep=True)
    if project_policy.get("research_depth"):
        result.research.depth = project_policy["research_depth"]
    if project_policy.get("research_breadth"):
        result.research.breadth = project_policy["research_breadth"]
    return result


def expected_search_requests(config: Configuration) -> int:
    if config.research.source == "local":
        return 0
    passes = 2 if config.research.source == "hybrid" else 1
    volume = passes * ((config.research.max_iterations + 1) * config.research.breadth + 1)
    return volume * (
        config.research.breadth ** (config.research.depth - 1)
        if config.research.mode == "deep"
        else 1
    )


def search_components(
    usage: dict[str, Any], config: Configuration, *, missing_history: bool = False
) -> CostComponents:
    if config.research.source == "local":
        return CostComponents()
    search = usage.get("search_usage", {})
    attempts = search.get("attempts", [])
    estimate = Decimal(0)
    unknown = []
    if attempts:
        for request in unique_receipts(attempts):
            credits = request.get("credits")
            if credits is None:
                credits = 2 if request.get("search_depth") == "advanced" else 1
                unknown.append("tavily_credit_consumption_unconfirmed")
            estimate += Decimal(str(credits)) * Decimal(
                str(config.accounting.search_usd_per_credit)
            )
        if search.get("in_flight"):
            unknown.append("interrupted_search_requests")
            estimate += (
                Decimal(str(search["in_flight"]))
                * 2
                * Decimal(str(config.accounting.search_usd_per_credit))
            )
    else:
        estimate = Decimal(expected_search_requests(config)) * Decimal(
            str(config.accounting.search_usd_per_credit)
        )
        unknown.append(
            "historical_search_request_count_unknown" if missing_history else "search_usage_missing"
        )
    return CostComponents(
        search_estimated=estimate,
        contingency=Decimal(str(config.accounting.search_contingency_usd))
        if unknown
        else Decimal(0),
        unknown_components=unknown,
        breakdown=[
            {
                "provider": "tavily",
                "agent": "researcher",
                "kind": "search_estimated",
                "amount": str(estimate),
            }
        ],
    )


def interrupted_components(
    measured: CostComponents, allocation: Decimal, policy: AccountingPolicy
) -> CostComponents:
    # Preserve the full unmeasured allocation as exposure when dispatch outcome is unknown.
    # Do not call the exposure confirmed or token-estimated expenditure.
    remaining = max(Decimal(0), allocation - measured.exposure)
    contingency = (
        remaining * Decimal(str(policy.interrupted_contingency_fraction))
        if remaining
        else Decimal(str(policy.interrupted_minimum_contingency_usd))
    )
    return combine(
        [
            measured,
            CostComponents(
                unreconciled=max(Decimal(0), remaining - contingency),
                contingency=contingency,
                unknown_components=["interrupted_operation_without_complete_receipt"],
            ),
        ]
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


async def task_components(
    session: AsyncSession,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    config: Configuration,
    *,
    failed: bool = False,
    allocation: Decimal = Decimal(0),
) -> CostComponents:
    run = await session.get(ResearchRun, run_id)
    config = scoped_configuration(config, run.provenance.get("project_config", {}) if run else {})
    executions = await unsettled_executions(session, run_id, task_id)
    parts = []
    worker_usage: dict[str, Any] = {}
    unmeasured = False
    for execution in executions:
        metadata = execution.provenance
        component, unknown_dispatch = await execution_components(
            session, execution, unsettled_only=True
        )
        parts.append(component)
        if execution.agent == "researcher":
            worker_usage = metadata.get("worker_usage", metadata)
            # Search completeness is independent from completion of model usage.
            complete = (
                worker_usage.get("usage_complete")
                if "worker_usage" in metadata
                else metadata.get("model_usage_complete", metadata.get("usage_complete"))
            )
        else:
            complete = metadata.get("usage_complete")
        attempts = metadata.get("attempts") or metadata.get("failure", {}).get("attempts", [])
        undispatched = metadata.get("failure", {}).get("dispatched") is False or (
            bool(attempts) and not any(a.get("dispatched") for a in attempts)
        )
        unmeasured |= (
            unknown_dispatch
            if execution.agent != "researcher"
            else not complete and not undispatched
        )
    result = combine(parts)
    if unmeasured:
        return interrupted_components(result, allocation, config.accounting)
    return (
        combine([result, search_components(worker_usage, config)])
        if any(e.agent == "researcher" for e in executions)
        else result
    )


async def execution_components(
    session: AsyncSession,
    execution: AgentExecution,
    *,
    unsettled_only: bool = False,
    billed: dict[str, dict[str, Any]] | None = None,
) -> tuple[CostComponents, bool]:
    """Return components and whether any provider dispatch remains *unbounded*.

    Local document operations have no billable transport. Tracked provider operations
    reconcile each durable dispatch; legacy receipts remain conservative when uncertain.
    A reviewed bounded missing receipt remains explicitly unreconciled expenditure,
    but need not immobilize the entire remaining task allocation.
    """
    metadata = execution.provenance
    if execution.agent in {"acquisition_fetch", "acquisition_snapshot"}:
        return CostComponents(), False
    tracking = metadata.get("dispatch_attempt")
    if tracking:
        events = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == execution.run_id,
                    AuditEvent.details["execution_id"].astext == str(execution.id),
                    AuditEvent.project_id == execution.project_id,
                    AuditEvent.event.in_(["provider_dispatch_started", "provider_usage_received"]),
                )
            )
        )
        starts = {
            e.details["dispatch_id"]: e.details
            for e in events
            if e.event == "provider_dispatch_started"
        }
        if unsettled_only and starts:
            settlements = await session.scalars(
                select(UsageRecord).where(
                    UsageRecord.project_id == execution.project_id,
                    UsageRecord.run_id == execution.run_id,
                    UsageRecord.details["charged_execution_ids"].contains([str(execution.id)]),
                )
            )
            for entry in settlements:
                if "charged_dispatch_ids" in entry.details:
                    for identifier in entry.details["charged_dispatch_ids"]:
                        starts.pop(identifier, None)
                else:
                    # A legacy settlement is closed. Historical differences require an
                    # audited adjustment; a new attempt can only charge later dispatches.
                    for event in events:
                        if event.created_at <= entry.created_at:
                            starts.pop(event.details["dispatch_id"], None)
        dispatched = set(starts)
        receipts = {
            e.details["dispatch_id"]: e.details
            for e in events
            if e.event == "provider_usage_received"
        }
        if billed is not None:
            billed.update({i: receipts.get(i, {}).get("receipt", {}) for i in dispatched})
        parts = []
        completed_dispatches: set[str] = set()
        for dispatch_id in dispatched:
            detail = receipts.get(dispatch_id)
            if not detail:
                continue
            receipt = detail["receipt"]
            if detail["kind"] == "model":
                parts.append(
                    components_from_usage({"usage_receipts": [receipt]}, agent=execution.agent)
                )
                if receipt.get("usage_available"):
                    completed_dispatches.add(dispatch_id)
            elif receipt.get("credits") is not None:
                amount = Decimal(str(receipt["credits"])) * Decimal(str(receipt["usd_per_credit"]))
                parts.append(
                    CostComponents(
                        search_estimated=amount,
                        breakdown=[
                            {
                                "provider": "tavily",
                                "agent": execution.agent,
                                "kind": "search_estimated",
                                "amount": str(amount),
                                "receipt_id": receipt.get("request_id"),
                                "basis": "provider-reported credits at standard USD/credit",
                            }
                        ],
                    )
                )
                completed_dispatches.add(dispatch_id)
        missing = dispatched - completed_dispatches
        # Historical bounds become usable only via an approved immutable
        # adjustment. New dispatches can carry a bound recorded at dispatch time.
        approved_bounds = await _approved_dispatch_bounds(session, execution) if missing else {}
        for dispatch_id in missing:
            candidate = starts[dispatch_id].get("exposure_bound") or approved_bounds.get(
                dispatch_id
            )
            bound = validated_exposure_bound(
                candidate, provider=execution.provider or "", model=execution.model or ""
            )
            if bound is None:
                continue
            parts.append(
                CostComponents(
                    unreconciled=bound.unreconciled_upper_bound,
                    contingency=bound.contingency,
                    unknown_components=[f"provider_usage_receipt_missing:{dispatch_id}"],
                    breakdown=[
                        {
                            "provider": execution.provider,
                            "agent": execution.agent,
                            "kind": "bounded_unreceipted_dispatch",
                            "amount": "0",  # exposure is separately attributed below known expenditure
                            "execution_id": str(execution.id),
                            "dispatch_id": dispatch_id,
                            "exposure_bound": bound.model_dump(mode="json"),
                        }
                    ],
                )
            )
            completed_dispatches.add(dispatch_id)  # financially bounded, not receipted
        return combine(parts), bool(dispatched - completed_dispatches)
    components = components_from_usage(
        metadata, provider=execution.provider or "unknown", agent=execution.agent
    )
    attempts = metadata.get("attempts") or metadata.get("failure", {}).get("attempts", [])
    if attempts:
        dispatched_attempts = [a for a in attempts if a.get("dispatched")]
        if not dispatched_attempts:
            return components, False
        # Completed search credit receipts need no unknown exposure merely because
        # their dollar conversion is estimated rather than invoiced.
        if execution.agent == "acquisition_search":
            complete = all(
                a.get("status") == "completed" and a.get("credits") is not None
                for a in dispatched_attempts
            )
            if complete:
                components.unknown_components = []
                components.contingency = Decimal(0)
                if components.search_estimated and not any(
                    row.get("kind") == "search_estimated" for row in components.breakdown
                ):
                    components.breakdown.append(
                        {
                            "provider": "tavily",
                            "agent": execution.agent,
                            "kind": "search_estimated",
                            "amount": str(components.search_estimated),
                            "request_ids": [a.get("request_id") for a in dispatched_attempts],
                            "basis": "existing standard-rate estimate; complete provider credit receipts, not a USD invoice",
                        }
                    )
            return components, not complete
        if all(a.get("usage_available") for a in dispatched_attempts) and metadata.get(
            "usage_receipts"
        ):
            return components, False
        return components, True
    complete = (
        execution.provider in {"synthetic", "cache", "local", "local_retrieval"}
        or metadata.get("usage_complete")
        or metadata.get("failure", {}).get("dispatched") is False
    )
    return components, not bool(complete)


async def _approved_dispatch_bounds(
    session: AsyncSession, execution: AgentExecution
) -> dict[str, Any]:
    """Read only the latest approved revision for each ledger owner in this task."""
    available = await session.scalar(
        text("SELECT to_regclass('research.accounting_adjustments') IS NOT NULL")
    )
    if not available:
        return {}
    revisions = await session.scalars(
        select(AccountingAdjustment)
        .join(UsageRecord, UsageRecord.id == AccountingAdjustment.usage_id)
        .where(
            AccountingAdjustment.project_id == execution.project_id,
            UsageRecord.run_id == execution.run_id,
            UsageRecord.task_id == execution.task_id,
        )
        .order_by(AccountingAdjustment.revision.desc())
    )
    seen = set()
    bounds = {}
    for revision in revisions:
        if revision.usage_id in seen:
            continue
        seen.add(revision.usage_id)
        if revision.actor not in {"human", "provider_reconciler"}:
            continue
        for row in revision.after.get("breakdown", []):
            if (
                row.get("kind") == "bounded_unreceipted_dispatch"
                and row.get("execution_id") == str(execution.id)
                and row.get("dispatch_id")
            ):
                bounds[row["dispatch_id"]] = row.get("exposure_bound")
    return bounds


async def research_task_ids(
    session: AsyncSession, run_id: uuid.UUID, task_id: uuid.UUID | None
) -> set[uuid.UUID]:
    """Resource/knowledge scope for an explicitly linked canonical continuation.

    A retry has its own financial settlement. Only a reviewed continuation may
    inherit the consumed resources and retained knowledge of its retry ancestry.
    The declared lineage is checked against durable tasks rather than trusted as
    an arbitrary list of task identifiers.
    """
    if task_id is None:
        return set()
    task = await session.get(ResearchTask, task_id)
    if task is None:
        raise ValueError("Research task does not exist")
    run = await session.get(ResearchRun, run_id)
    if run is None or run.project_id != task.project_id:
        raise ValueError("Research task is outside the run project")
    continuation = task.provenance.get("research_continuation")
    if not continuation:
        return {task_id}
    if run.provenance.get("execution_protocol") != "canonical-v1" or continuation.get(
        "source_run_id"
    ) != str(run_id):
        raise ValueError("Research continuation requires its original canonical run")
    try:
        declared = [uuid.UUID(value) for value in continuation["source_task_ids"]]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Research continuation has invalid source task identifiers") from exc
    if not declared or len(set(declared)) != len(declared):
        raise ValueError("Research continuation requires distinct source tasks")
    lineage = {task_id}
    ancestor_ids: set[uuid.UUID] = set()
    cursor = task
    while parent_id := cursor.provenance.get("retry_of"):
        try:
            identifier = uuid.UUID(parent_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Research continuation has an invalid retry ancestor") from exc
        if identifier in lineage:
            raise ValueError("Research continuation retry lineage contains a cycle")
        ancestor = await session.get(ResearchTask, identifier)
        if (
            ancestor is None
            or ancestor.project_id != task.project_id
            or ancestor.provenance.get("run_id") != str(run_id)
        ):
            raise ValueError("Research continuation source task is outside its project or run")
        lineage.add(identifier)
        ancestor_ids.add(identifier)
        cursor = ancestor
    if ancestor_ids != set(declared):
        raise ValueError("Research continuation source tasks do not match retry ancestry")
    return lineage


async def investigation_active_seconds(
    session: AsyncSession, run_id: uuid.UUID, task_id: uuid.UUID
) -> float:
    """Keep the cumulative task clock across linked attempts without copying rows."""
    task_ids = await research_task_ids(session, run_id, task_id)
    completed = await session.scalars(
        select(AgentExecution.duration_seconds).where(
            AgentExecution.run_id == run_id,
            AgentExecution.task_id.in_(task_ids),
            AgentExecution.status == "completed",
        )
    )
    failures = await session.scalars(
        select(AuditEvent).where(
            AuditEvent.run_id == run_id,
            AuditEvent.task_id.in_(task_ids),
            AuditEvent.event == "agent_operation_failed",
        )
    )
    return sum(float(seconds or 0) for seconds in completed) + sum(
        float(event.details.get("duration_seconds") or 0) for event in failures
    )


async def dispatched_provider_calls(
    session: AsyncSession, run_id: uuid.UUID, task_id: uuid.UUID
) -> int:
    """Count durable dispatches and standalone worker checkpoint calls, excluding fetches/cache."""
    task_ids = await research_task_ids(session, run_id, task_id)
    events = list(
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.run_id == run_id,
                AuditEvent.task_id.in_(task_ids),
                AuditEvent.event == "provider_dispatch_started",
            )
        )
    )
    calls = len({e.details["dispatch_id"] for e in events})
    workers = list(
        await session.scalars(
            select(AgentExecution).where(
                AgentExecution.run_id == run_id,
                AgentExecution.task_id.in_(task_ids),
                AgentExecution.agent.in_(["researcher", "acquisition_writer"]),
            )
        )
    )
    for worker in workers:
        failures = list(
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == run_id,
                    AuditEvent.task_id.in_(task_ids),
                    AuditEvent.event == "agent_failed_usage",
                    AuditEvent.details["execution_id"].astext == str(worker.id),
                )
            )
        )
        calls += sum(int(e.details.get("usage", {}).get("model_calls") or 0) for e in failures)
        # A failed attempt is already represented by its immutable usage audit;
        # the current successful retry is separate, even when both have one call.
        if worker.status == "completed" or not failures:
            usage = worker.provenance.get("worker_usage", worker.provenance)
            calls += int(usage.get("model_calls") or 0)
    return calls


async def cumulative_model_dispatches(
    session: AsyncSession, run_id: uuid.UUID, task_id: uuid.UUID | None
) -> int:
    """Count actual model transports, including archived pre-instrumentation calls.

    Operation rows, retry counters and financial guards are not dispatches. Durable
    starts include failed connection attempts; legacy receipt/attempt identities
    retain earlier paid calls without counting the same receipt twice.
    """
    task_ids = await research_task_ids(session, run_id, task_id)
    operations = list(
        await session.scalars(
            select(AgentExecution).where(
                AgentExecution.run_id == run_id,
                AgentExecution.task_id.in_(task_ids)
                if task_id is not None
                else AgentExecution.task_id.is_(None),
                AgentExecution.agent.not_in(
                    ["acquisition_search", "acquisition_fetch", "acquisition_snapshot"]
                ),
            )
        )
    )
    events = list(
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.run_id == run_id,
                AuditEvent.task_id.in_(task_ids)
                if task_id is not None
                else AuditEvent.task_id.is_(None),
                AuditEvent.event.in_(
                    [
                        "provider_dispatch_started",
                        "provider_usage_received",
                        "provider_receipts",
                        "agent_failed_usage",
                    ]
                ),
            )
        )
    )
    starts = {
        event.details["dispatch_id"]: event.details
        for event in events
        if event.event == "provider_dispatch_started" and event.details.get("kind") == "model"
    }
    tracked_operations = {row.get("execution_id") for row in starts.values()}

    def receipt_identity(receipt: dict[str, Any]) -> tuple[str, str] | None:
        identifier = (
            receipt.get("generation_id")
            or receipt.get("request_id")
            or receipt.get("local_callback_id")
        )
        return (str(receipt.get("provider") or ""), str(identifier)) if identifier else None

    covered_receipts = {
        identity
        for event in events
        if event.event == "provider_usage_received"
        and event.details.get("dispatch_id") in starts
        and (identity := receipt_identity(event.details.get("receipt", {}))) is not None
    }
    legacy_receipts: set[tuple[str, str]] = set()
    legacy_anonymous: set[tuple[str, str]] = set()

    def include(metadata: dict[str, Any], operation_id: str, origin: str) -> None:
        receipts = unique_receipts(metadata.get("usage_receipts", metadata.get("receipts", [])))
        attempts = metadata.get("attempts") or metadata.get("failure", {}).get("attempts", [])
        for index, receipt in enumerate(receipts):
            identity = receipt_identity(receipt)
            if identity is not None:
                if identity not in covered_receipts:
                    legacy_receipts.add(identity)
            elif receipt.get("usage_available") and operation_id not in tracked_operations:
                # No token-count deduplication: distinct equal-cost calls remain
                # distinct. Stable operation/start evidence deduplicates mirrors.
                started = attempts[index].get("started_at") if index < len(attempts) else None
                legacy_anonymous.add((operation_id, str(started or f"{origin}:receipt:{index}")))
        for index, attempt in enumerate(attempts):
            if not attempt.get("dispatched"):
                continue
            identity = receipt_identity(attempt)
            if identity is not None:
                if identity not in covered_receipts:
                    legacy_receipts.add(identity)
            elif operation_id not in tracked_operations:
                started = attempt.get("started_at")
                legacy_anonymous.add((operation_id, str(started or f"{origin}:attempt:{index}")))

    for operation in operations:
        include(operation.provenance, str(operation.id), str(operation.id))
    for event in events:
        if event.event in {"provider_receipts", "agent_failed_usage"}:
            metadata = event.details.get("usage", event.details)
            if metadata.get("provider") == "tavily":
                continue
            include(metadata, str(event.details.get("execution_id") or event.id), str(event.id))
    return len(starts) + len(legacy_receipts) + len(legacy_anonymous)


async def reservation_estimate(
    session: AsyncSession, project_id: uuid.UUID, config: Configuration, cap: Decimal
) -> Decimal:
    if not config.accounting.adaptive_reservations:
        return cap
    samples = list(
        await session.scalars(
            select(UsageRecord).where(
                UsageRecord.project_id == project_id, UsageRecord.task_id.is_not(None)
            )
        )
    )
    forecasts = []
    for sample in samples:
        if not sample.details.get("worker_usage", {}).get("usage_complete"):
            continue
        actual = Decimal(str(sample.details.get("actual_known_cost") or 0))
        known = Decimal(
            str(
                sample.details.get("accounted_components")
                or (
                    float(sample.details.get("agent_estimated_cost") or 0)
                    + float(sample.details.get("worker_usage", {}).get("accounted_cost") or 0)
                )
            )
        )
        known = max(known, actual)
        old_run = await session.get(ResearchRun, sample.run_id)
        if not old_run:
            continue
        old = scoped_configuration(
            Configuration.model_validate(old_run.settings),
            old_run.provenance.get("project_config", {}),
        )
        # Use the largest scaling factor; never shrink a measured historical sample.
        old_worker = old.models.get(old.research.smart_profile or old.agents.get("researcher", ""))
        new_worker = config.models.get(
            config.research.smart_profile or config.agents.get("researcher", "")
        )
        factor = max(
            1,
            config.research.timeout / old.research.timeout,
            config.research.depth / old.research.depth,
            config.research.breadth / old.research.breadth,
            expected_search_requests(config) / max(1, expected_search_requests(old)),
        )
        if old_worker and new_worker:
            factor = max(
                factor,
                new_worker.max_output_tokens / old_worker.max_output_tokens,
                new_worker.output_per_million / max(old_worker.output_per_million, 0.000001),
                new_worker.input_per_million / max(old_worker.input_per_million, 0.000001),
            )
        for role, new_name in config.agents.items():
            if role == "embeddings":
                continue
            old_profile = old.models.get(old.agents.get(role, ""))
            new_profile = config.models[new_name]
            if old_profile:
                factor = max(
                    factor,
                    new_profile.max_output_tokens / old_profile.max_output_tokens,
                    new_profile.input_per_million / max(old_profile.input_per_million, 0.000001),
                    new_profile.output_per_million / max(old_profile.output_per_million, 0.000001),
                )
            else:
                factor = max(factor, 2)
        factor = max(factor, config.workflow.verification_passes / old.workflow.verification_passes)
        forecasts.append(
            known * Decimal(str(factor)) * Decimal(str(config.accounting.historical_multiplier))
        )
    model_forecast = max(forecasts, default=Decimal(str(config.accounting.cold_model_estimate)))
    forecast = max(
        Decimal(str(config.accounting.minimum_task_reservation)),
        model_forecast + search_components({}, config).exposure,
    )
    step = Decimal(str(config.accounting.reservation_step))
    # If the requested quality cannot fit a task ceiling, use its full ceiling;
    # subsequent per-call guards still prevent calls beyond the remaining allocation.
    return min(cap, (forecast / step).to_integral_value(rounding=ROUND_CEILING) * step)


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


async def unsettled_executions(
    session: AsyncSession, run_id: uuid.UUID, task_id: uuid.UUID | None
) -> list[AgentExecution]:
    rows = list(
        await session.scalars(
            select(AgentExecution).where(
                AgentExecution.run_id == run_id, AgentExecution.task_id == task_id
            )
        )
    )
    entries = list(
        await session.scalars(
            select(UsageRecord).where(UsageRecord.run_id == run_id, UsageRecord.task_id == task_id)
        )
    )
    charged = {key for entry in entries for key in entry.details.get("charged_operation_keys", [])}
    return [row for row in rows if f"{row.id}:retry:{row.retry_count}" not in charged]
