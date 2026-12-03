"""Question-driven scheduling over the existing persisted acquisition components.

No new evidence model or worker: coverage selects bounded work; a report is
durable before optional criticism. Deferred corpus material remains untouched.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from sqlalchemy import select

from research_engine.agents.acquisition import SearchQuery
from research_engine.db.models import Artifact, ResearchRun
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.diagnostics import ExecutionDeadlineError
from research_engine.services.acquisition import AcquisitionOutcome, EvidenceAcquisition
from research_engine.services.acquisition_store import digest
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.retrieval import canonical_url
from research_engine.services.search import request_key, request_parameters
from research_engine.workers.base import WorkerResult


def _normal(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def deduplicate_gaps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge observations, never their evidence verdicts or qualification scope."""
    groups: list[dict[str, Any]] = []
    for row in rows:
        text = str(row.get("text") or row.get("question") or "").strip()
        if not text:
            continue
        scope = (row.get("requirement_id"), row.get("jurisdiction"), bool(row.get("human_only")))
        tokens = set(_normal(text).split())
        match = None
        for group in groups:
            if scope != group["_scope"]:
                continue
            other = group["_tokens"]
            similarity = len(tokens & other) / max(1, len(tokens | other))
            same_key = row.get("key") and row.get("key") == group["key"]
            if same_key or similarity >= 0.72:
                match = group
                break
        if match is None:
            match = {
                **row,
                "text": text,
                "key": row.get("key") or digest(json.dumps([scope, _normal(text)])),
                "observations": [],
                "provisional": True,
                "_scope": scope,
                "_tokens": tokens,
            }
            groups.append(match)
        observation = {k: v for k, v in row.items() if k != "observations"}
        for item in [observation, *row.get("observations", [])]:
            if item not in match["observations"]:
                match["observations"].append(item)
    return [{k: v for k, v in g.items() if not k.startswith("_")} for g in groups]


def progress_signature(coverage: dict[str, Any]) -> tuple[Any, ...]:
    """Progress concerns original answers and their support, never corpus size."""
    return tuple(
        sorted(
            (
                r["requirement_id"],
                r.get("state", "supported" if r.get("satisfied") else "unresolved"),
                tuple(sorted(r.get("supporting_evidence_ids", r.get("evidence_ids", [])))),
                tuple(sorted(g.get("key", _normal(g.get("text", ""))) for g in r.get("gaps", []))),
            )
            for r in coverage.get("requirements", [])
        )
    )


def answers_improved(before: dict[str, Any], after: dict[str, Any]) -> bool:
    previous = {r["requirement_id"]: r for r in before.get("requirements", [])}
    rank = {"unresolved": 0, "partial": 1, "supported": 2}
    for row in after.get("requirements", []):
        old = previous.get(row["requirement_id"], {})
        if rank.get(row.get("state", "unresolved"), 0) > rank.get(
            old.get("state", "unresolved"), 0
        ):
            return True
        support = set(row.get("supporting_evidence_ids", row.get("evidence_ids", [])))
        prior_support = set(old.get("supporting_evidence_ids", old.get("evidence_ids", [])))
        if support - prior_support:
            return True
        gaps = {g.get("key") for g in row.get("gaps", [])}
        prior_gaps = {g.get("key") for g in old.get("gaps", [])}
        if prior_gaps and gaps < prior_gaps:
            return True
    return False


def query_work_key(query: SearchQuery, gaps: list[dict[str, Any]]) -> str:
    """Duplicate observations cannot schedule the same normalized scoped query.

    A broad shared gap alone must not collapse materially different questions,
    original domains, languages or jurisdictions into a single search.
    """
    return digest(
        json.dumps(
            [
                sorted(query.requirement_ids),
                query.language,
                query.jurisdiction,
                query.intent,
                query.source_type,
                sorted(query.restricted_domains),
                sorted(query.preferred_domains),
                _normal(query.query),
            ],
            ensure_ascii=False,
        )
    )


async def load_question_state(controller: Any) -> dict[str, Any]:
    async with controller.engine.db.transaction() as session:
        rows = list(
            await session.scalars(
                select(Artifact)
                .where(
                    Artifact.run_id == controller.run_id,
                    Artifact.task_id == controller.task_id,
                    Artifact.kind == "acquisition_question_state",
                )
                .order_by(Artifact.created_at.desc(), Artifact.id.desc())
            )
        )
    for row in rows:
        data = json.loads(
            controller.engine.artifacts.read(controller.project_id, row.location, row.content_hash)
        )
        if data.get("investigation_epoch") == controller.epoch:
            return dict(data)
    return {
        "round": controller.round,
        "attempted_work": [],
        "completed_queries": [],
        "deferred_stages": [],
        "gap_leads": [],
        "coverage": {},
    }


async def _approved_leads(controller: Any) -> list[dict[str, Any]]:
    async with controller.engine.db.transaction() as session:
        run = await session.get(ResearchRun, controller.run_id)
        return (
            list((run.provenance.get("question_orchestration") or {}).get("gap_leads", []))
            if run
            else []
        )


async def run_questions(
    controller: Any,
    brief: dict[str, Any],
    document_paths: list[str],
    pc: ProjectResearchConfig,
) -> AcquisitionOutcome:
    c = controller
    state: dict[str, Any] = {}
    coverage: dict[str, Any] = {
        "complete": False,
        "requirements": [],
        "gaps": [],
        "stop_reason": "processing_incomplete",
    }
    technical = False
    report = ""

    async def defer(stage: str, error: Exception) -> None:
        state.setdefault("deferred_stages", []).append(
            {"stage": stage, "error_type": type(error).__name__, "reason": str(error)}
        )
        await c.checkpoint("acquisition_question_state", state)

    try:
        await c._revision()
        await c.load_inputs(brief, document_paths, pc)
        await EvidenceAcquisition.restore(c)
        for document in c.inputs["document_manifests"]:
            if document.get("excluded"):
                c.limit_gaps.append(document["excluded"])
            else:
                from pathlib import Path

                await c.acquire(
                    "https://documents.invalid/" + document["hash"],
                    document["title"],
                    local=Path(document["path"]),
                )
        await c.restore_processing_v2()
        state = await load_question_state(c)
        active = state.pop("active_processing", None)
        if active and active not in state.setdefault("pending_processing", []):
            state["pending_processing"].append(active)
        approved_leads = await _approved_leads(c)
        state["gap_leads"] = deduplicate_gaps([*state.get("gap_leads", []), *approved_leads])
        c.round = max(c.round, int(state.get("round", 0)))
        # This is deliberately before any new search, extraction, verification or
        # criticism, regardless of the amount of unfinished historical material.
        coverage = await c.assess_questions(pc, gap_leads=approved_leads)
        state["coverage"] = coverage
        state["gap_leads"] = deduplicate_gaps(
            [*state["gap_leads"], *coverage.get("question_gaps", [])]
        )
        await c.checkpoint("acquisition_question_state", state)

        # Imported backgrounds remain available, but are processed only if a
        # selected question requires them; they never establish original support.
        attempted = set(state.get("attempted_work", []))
        while not coverage.get("complete"):
            prior_coverage = coverage
            proposed = [SearchQuery.model_validate(q) for q in coverage.get("followup_queries", [])]
            proposed.extend(
                SearchQuery.model_validate(item["query"])
                for item in state.get("queued_queries", [])
                if item["work_key"] not in attempted
            )
            if c.round >= c.config.max_rounds:
                proposed = []
            # Relevance follows the original question order and explicit coverage
            # state; neither UUID nor claim insertion order determines the work.
            question_order = {
                r["requirement_id"]: i for i, r in enumerate(coverage.get("requirements", []))
            }
            proposed.sort(
                key=lambda q: min(
                    (question_order.get(i, 999) for i in q.requirement_ids), default=999
                )
            )
            selected: list[tuple[str, SearchQuery]] = []
            for query in proposed:
                c.validate_query(query)
                work_key = query_work_key(query, state["gap_leads"])
                if work_key in attempted or any(key == work_key for key, _ in selected):
                    state.setdefault("deduplicated_queries", []).append(
                        query.model_dump(mode="json")
                    )
                    continue
                selected.append((work_key, query))
            pending = state.get("pending_processing", [])
            resumed = pending.pop(0) if not selected and pending else None
            if not selected and not resumed:
                if coverage.get("stop_reason") not in {
                    "coverage_stage_budget_exhausted",
                    "resource_limit",
                }:
                    coverage["stop_reason"] = "no_new_question_directed_work"
                break
            state["queued_queries"] = [
                {"work_key": k, "query": q.model_dump(mode="json")} for k, q in selected
            ]
            await c.checkpoint("acquisition_question_state", state)
            newly_acquired: set[str] = set(resumed.get("document_ids", [])) if resumed else set()
            focus: set[str] = set(resumed.get("requirement_ids", [])) if resumed else set()
            focus_text: list[str] = [resumed["focus_text"]] if resumed else []
            did_dispatch_search = False
            new_search_requests = 0
            for work_key, query in selected[: c.config.queries_per_round]:
                if (
                    len(c.queries) >= c.config.max_queries
                    and request_key(request_parameters(query, c.config)) not in c.queries
                ):
                    await defer(
                        "acquisition",
                        BudgetExhausted("Cumulative query ceiling reached; queued work preserved"),
                    )
                    break
                try:
                    before = {r.document_id for r in c.documents.values() if r.document_id}
                    was_cached = request_key(request_parameters(query, c.config)) in c.queries
                    page = await c.search(query)
                    did_dispatch_search = True
                    new_search_requests += not was_cached
                    for result in page.results:
                        await c.acquire(result.url, result.title, query)
                        try:
                            url = canonical_url(result.url)
                        except ValueError:
                            url = result.url
                        receipt = c.documents.get(digest(url))
                        if receipt and receipt.document_id:
                            newly_acquired.add(receipt.document_id)
                    newly_acquired.update(
                        {r.document_id for r in c.documents.values() if r.document_id} - before
                    )
                    focus.update(query.requirement_ids)
                    focus_text.append(query.query)
                    attempted.add(work_key)
                    state.setdefault("completed_queries", []).append(work_key)
                    state["attempted_work"] = sorted(attempted)
                    state["active_processing"] = {
                        "document_ids": sorted(newly_acquired),
                        "requirement_ids": sorted(focus),
                        "focus_text": " ".join(focus_text),
                    }
                    await c.checkpoint("acquisition_question_state", state)
                except (BudgetExhausted, ExecutionDeadlineError) as error:
                    await defer("acquisition", error)
                    break
            if new_search_requests:
                c.round += 1
                state["round"] = c.round
                await c.checkpoint(
                    "acquisition_round", {"round": c.round, "config_hash": c.config_hash}
                )
            if focus:
                text = " ".join([*(c.requirements[i] for i in focus), *focus_text])
                focus_key = digest(json.dumps(sorted(focus)))
                frontier = {
                    "document_ids": sorted(newly_acquired),
                    "requirement_ids": sorted(focus),
                    "focus_text": text,
                }
                state["active_processing"] = frontier
                await c.checkpoint("acquisition_question_state", state)
                interrupted = False
                extraction: dict[str, Any] = {}
                verification: dict[str, Any] = {}
                try:
                    extraction = await c.extract(
                        max_batches=2,
                        requirement_ids=focus,
                        source_document_ids=newly_acquired or None,
                        max_passages=24,
                        verification_max_groups=0,
                        focus_text=text,
                        focus_key=focus_key,
                    )
                except (BudgetExhausted, ExecutionDeadlineError) as error:
                    interrupted = True
                    await defer("extraction", error)
                try:
                    verification = await c.verify(
                        max_groups=2,
                        requirement_ids=focus,
                        source_document_ids=newly_acquired or None,
                        focus_text=text,
                        focus_key=focus_key,
                    )
                except (BudgetExhausted, ExecutionDeadlineError) as error:
                    interrupted = True
                    await defer("verification", error)
                state.pop("active_processing", None)
                if (
                    interrupted
                    or extraction.get("pending_available")
                    or verification.get("remaining_selected_links")
                ) and frontier not in pending:
                    pending.append(frontier)
                state["pending_processing"] = pending
                await c.checkpoint("acquisition_question_state", state)
            updated = await c.assess_questions(pc, gap_leads=approved_leads)
            coverage = updated
            state["coverage"] = coverage
            state["gap_leads"] = deduplicate_gaps(
                [*state["gap_leads"], *coverage.get("question_gaps", [])]
            )
            state["attempted_work"] = sorted(attempted)
            await c.checkpoint("acquisition_question_state", state)
            if (not did_dispatch_search and not resumed) or not answers_improved(
                prior_coverage, coverage
            ):
                if coverage.get("stop_reason") not in {
                    "coverage_stage_budget_exhausted",
                    "resource_limit",
                }:
                    coverage["stop_reason"] = "no_answer_progress"
                break
        if (
            not coverage.get("complete")
            and c.round >= c.config.max_rounds
            and coverage.get("stop_reason")
            not in {"coverage_stage_budget_exhausted", "resource_limit"}
        ):
            coverage["stop_reason"] = "acquisition_round_limit"
        coverage["deferred_stages"] = state.get("deferred_stages", [])
        coverage["provisional_gap_leads"] = state.get("gap_leads", [])
        # Durable answer first. Optional reviews can never be its prerequisite.
        report = await c.render_answer_report(coverage)
        await c.checkpoint("acquisition_answer_report", {"coverage": coverage, "report": report})
        try:
            critique = await c.review_material_conclusions(coverage, max_groups=1, max_originals=4)
            coverage["material_criticism"] = critique
            reviews = critique.get("reviews", [])
            critic_gaps = deduplicate_gaps(
                [
                    *critique.get("gaps", []),
                    *(gap for review in reviews for gap in review.get("gaps", [])),
                ]
            )
            conflicts = [pair for review in reviews for pair in review.get("contradictions", [])]
            needs_human = bool(
                critique.get("needs_human") or any(r.get("needs_human") for r in reviews)
            )
            if critic_gaps or critique.get("critical_blocker") or conflicts or needs_human:
                coverage["complete"] = False
                coverage.setdefault("gaps", []).extend(g["text"] for g in critic_gaps)
                coverage["contradictions"] = conflicts
                if needs_human:
                    coverage.setdefault("human_questions", []).append(
                        "Material conclusion review requires human validation; no decision has been approved"
                    )
                coverage["stop_reason"] = "material_conclusion_deficiencies"
        except (BudgetExhausted, ExecutionDeadlineError) as error:
            await defer("criticism", error)
        coverage["deferred_stages"] = state.get("deferred_stages", [])
        report = await c.render_answer_report(coverage)
    except Exception as error:
        from research_engine.services.acquisition_v2 import recoverable_output

        progress = getattr(c, "question_coverage_progress", {})
        if progress.get("requirements"):
            prior = {r["requirement_id"]: r for r in coverage.get("requirements", [])}
            prior.update({r["requirement_id"]: r for r in progress["requirements"]})
            coverage["requirements"] = list(prior.values())

        if isinstance(error, (BudgetExhausted, ExecutionDeadlineError)) or recoverable_output(
            error
        ):
            coverage["complete"] = False
            coverage["stop_reason"] = (
                "resource_limit"
                if isinstance(error, (BudgetExhausted, ExecutionDeadlineError))
                else "model_output_repair_exhausted"
            )
        else:
            technical = True
            coverage["complete"] = False
            coverage["stop_reason"] = "technical_processing_failure"
        coverage.setdefault("gaps", []).append(f"{type(error).__name__}: {error}")
        answered = {r["requirement_id"] for r in coverage.get("requirements", [])}
        if set(c.requirements) - answered:
            coverage.setdefault("requirements", []).extend(
                [
                    {
                        "requirement_id": i,
                        "requirement": text,
                        "state": "unresolved",
                        "satisfied": False,
                        "provisional_answer": "Assessment incomplete; no answer inferred.",
                        "evidence_ids": [],
                        "gaps": [],
                    }
                    for i, text in c.requirements.items()
                    if i not in answered
                ]
            )
        report = await c.render_answer_report(coverage)
    coverage["technical_failure"] = technical
    state["coverage"] = coverage
    await c.checkpoint("acquisition_question_state", state)
    await c.checkpoint(
        "acquisition_outcome",
        {
            "coverage": coverage,
            "report": report,
            "config_hash": c.config_hash,
            "processing_version": 2,
            "orchestration": "question-driven-v1",
        },
    )
    return AcquisitionOutcome(
        WorkerResult(
            report=report,
            status="completed" if coverage.get("complete") else "partial",
            provider="evidence-first",
            diagnostics={"stage": "question_driven", "coverage": coverage},
            usage={
                "usage_complete": True,
                "worker_total_cost_complete": True,
                "accounted_in_stage_receipts": True,
            },
        ),
        bool(coverage.get("complete")),
        coverage,
        technical,
    )
