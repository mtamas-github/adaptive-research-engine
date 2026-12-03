"""Isolated native question-driven replay; all new model results are simulations.

Historical agricultural claims and evidence keep their original classifications.
Only an explicitly labelled, publisher-permitted owned fixture can acquire new
simulated verdicts. Provider transports are recorded HTTP, with external sockets
blocked, and the imported project is deleted after validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from research_engine.config import Configuration, Settings
from research_engine.db.models import ResearchRun
from research_engine.db.session import Database
from research_engine.providers.openai import StructuredProvider
from research_engine.services.acquisition_recovery import recover_acquisition
from research_engine.services.acquisition_resources import ResearchStageBudget
from research_engine.services.acquisition_scale_validation import (
    PROJECT_ID,
    RUN_ID,
    TASK_ID,
    OverlayStore,
    corpus_inventory,
    import_snapshot,
    remove_snapshot,
    validate_test_target,
)
from research_engine.services.processing_revision import revise_question_orchestration
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever
from research_engine.services.search import TavilySearchClient
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine

SIMULATION = "OFFLINE SIMULATION — technical fixture, not agricultural findings"
FIXTURE_URL = "https://alpha.example.org/owned-question-driven-original"


class QuestionReplayTransport:
    def __init__(self, inventory: dict[str, Any] | None = None):
        self.inventory = inventory or {"withheld_ids": [], "permission_held_ids": []}
        self.model_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.fetches: list[str] = []
        self.new_passages: set[str] = set()
        self.original_verification_attempts: list[str] = []

    def model_response(self, request: httpx.Request) -> httpx.Response:
        if request.url.host not in {"api.openai.com", "openrouter.ai"}:
            raise AssertionError("Unexpected offline model host")
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        context = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        self.model_calls.append({"schema": name, "context": context, "model": body["model"]})
        passage_rows = context.get("passages", [])
        if isinstance(passage_rows, dict):
            passage_rows = [{"passage_id": pid, **row} for pid, row in passage_rows.items()]
        for row in passage_rows:
            if row["passage_id"] in set(self.inventory["withheld_ids"]) | set(
                self.inventory["permission_held_ids"]
            ):
                raise AssertionError("Withheld original reached a simulated provider")
        value = self.value(name, context)
        input_tokens = math.ceil(len(request.content) / 4)
        output_tokens = math.ceil(len(json.dumps(value, ensure_ascii=False)) / 4) + 80
        return httpx.Response(
            200,
            headers={"x-request-id": f"offline-question-{len(self.model_calls)}"},
            json={
                "id": f"offline-question-{len(self.model_calls)}",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(value, ensure_ascii=False),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                    "completion_tokens_details": {"reasoning_tokens": 80},
                },
            },
            request=request,
        )

    def value(self, name: str, context: dict[str, Any]) -> dict[str, Any]:
        if name == "QuestionAssessment":
            scope = context["scope"]
            requirement = context["requirement_id"]
            evidence = [
                e["id"]
                for row in context["support"]
                for e in row["evidence"]
                if e["status"] == "verified" and e["stance"] == "supporting"
            ]
            query = {
                "query": f"OFFLINE SIMULATION original evidence for {requirement}",
                "requirement_ids": [requirement],
                "language": scope["languages"][0],
                "jurisdiction": scope["jurisdictions"][0],
                "source_type": "owned original fixture",
                "intent": "original",
                "preferred_domains": [],
                "restricted_domains": [],
            }
            request_more = not self.search_calls and requirement in {"req-1", "completion"}
            return {
                "requirement_id": requirement,
                "state": "partial" if evidence else "unresolved",
                "provisional_answer": SIMULATION
                + ": the retained registry supplies limited support; this workflow replay does not establish real business coverage.",
                "supporting_evidence_ids": evidence[:40],
                "gaps": [
                    {
                        "key": "offline-unresolved-scope",
                        "text": SIMULATION + ": requirement scope remains unresolved",
                        "human_only": False,
                    }
                ],
                # Deliberate duplicate: orchestration must deduplicate exact queries.
                "followup_queries": [query, query] if request_more else [],
                "additional_research_justified": request_more,
            }
        if name == "ExtractionChoices":
            rows = context["passages"]
            if isinstance(rows, dict):
                rows = [{"passage_id": key, **value} for key, value in rows.items()]
            claims = []
            outcomes = []
            for row in rows:
                marker = SIMULATION in row["text"]
                pid = row["passage_id"]
                if marker:
                    self.new_passages.add(pid)
                    claims.append(
                        {
                            "text": f"{SIMULATION}: retained fixture passage {pid} records the owned technical marker.",
                            "kind": "direct",
                            "requirement_ids": list(context["requirements"])[:1],
                            "applicable_jurisdictions": list(context["scope_jurisdictions"])[:1],
                            "legal_origin": None,
                            "time_period": "offline technical fixture",
                            "units": None,
                            "denominator": None,
                            "references": [{"passage_id": pid, "stance": "supporting"}],
                        }
                    )
                outcomes.append(
                    {
                        "passage_id": pid,
                        "languages": ["hu", "ro", "en"],
                        "material": True,
                        "status": "complete" if marker else "incomplete",
                        "rationale": SIMULATION
                        + (
                            ": owned fixture processed"
                            if marker
                            else ": genuine original remains unadjudicated"
                        ),
                    }
                )
            return {
                "claims": claims,
                "passages": outcomes,
                "overflow": False,
                "unresolved_questions": [],
            }
        if name == "VerificationChoices":
            verdicts = []
            for row in context["evidence"]:
                if not row["claim"]["text"].startswith(SIMULATION):
                    self.original_verification_attempts.append(row["evidence_id"])
                    # No simulated verdict may approve/reject a real proposition.
                    continue
                verdicts.append(
                    {
                        "evidence_id": row["evidence_id"],
                        "supported": True,
                        "jurisdiction_matches": True,
                        "scope_matches": True,
                        "time_matches": True,
                        "original_source": True,
                        "rationale": SIMULATION
                        + ": exact owned fixture supports its technical marker only",
                        "applicable_jurisdictions": row.get("applicable_jurisdictions", []),
                    }
                )
            return {"verdicts": verdicts}
        if name == "ReportSection":
            return {
                "title": SIMULATION,
                "statements": [
                    {
                        "claim_id": row["id"],
                        "evidence_ids": [e["id"] for e in row["evidence"]],
                        "classification": row["required_classification"],
                    }
                    for row in context["claims"]
                ],
            }
        if name == "FactualReview":
            raise AssertionError("Optional premium criticism must be blocked before model dispatch")
        raise AssertionError(f"Unexpected question-driven replay schema: {name}")

    def search_response(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "api.tavily.com":
            raise AssertionError("Unexpected offline search host")
        self.search_calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "request_id": f"offline-question-search-{len(self.search_calls)}",
                "usage": {"credits": 2},
                "results": [
                    {
                        "url": FIXTURE_URL,
                        "title": SIMULATION,
                        "content": SIMULATION + ": owned source for targeted workflow validation",
                        "score": 1.0,
                    }
                ],
            },
            request=request,
        )

    async def resolve(self, *args: Any, **kwargs: Any) -> Any:
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    def document_response(self, request: httpx.Request) -> httpx.Response:
        self.fetches.append(str(request.url))
        html = (
            "<html><head><title>"
            + SIMULATION
            + '</title><link rel="license" href="https://creativecommons.org/licenses/by/4.0/"></head><body>'
        )
        html += (
            "<p>"
            + SIMULATION
            + ": owned original technical marker. Magyar eredeti műszaki próba. Document original tehnic simulat.</p>"
        ) * 20
        html += "</body></html>"
        return httpx.Response(
            200,
            headers={
                "content-type": "text/html; charset=utf-8",
                "Link": '<https://creativecommons.org/licenses/by/4.0/>; rel="license"',
            },
            text=html,
            request=request,
        )


async def validate_question_corpus(
    settings: Settings,
    isolated_database_url: str,
    snapshot_path: Path,
    output: Path,
    *,
    gap_leads: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Replay the supported existing-run recovery against the current actual corpus."""
    validate_test_target(settings, isolated_database_url)
    raw = await asyncio.to_thread(snapshot_path.read_bytes)
    snapshot = json.loads(raw)
    if snapshot["project"]["id"] != str(PROJECT_ID):
        raise ValueError("The existing investigation snapshot is required")
    inventory = corpus_inventory(snapshot)
    before_verified = {
        e["id"] for e in snapshot["evidence"] if e["verification_status"] == "verified"
    }
    if len(before_verified) < 93:
        raise ValueError("Current replay requires the genuinely verified accumulated evidence")
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=True)
    guard: dict[str, Any] = {"active": True, "blocked": []}

    def network_guard(event: str, args: tuple[Any, ...]) -> None:
        if not guard["active"]:
            return
        if event == "socket.getaddrinfo" and str(args[0]) not in {"localhost", "127.0.0.1", "::1"}:
            guard["blocked"].append(event)
            raise RuntimeError("External DNS blocked during isolated question replay")
        if (
            event in {"socket.connect", "socket.sendto"}
            and isinstance(args[1], tuple)
            and not ipaddress.ip_address(args[1][0]).is_loopback
        ):
            guard["blocked"].append(event)
            raise RuntimeError("External network blocked during isolated question replay")

    sys.addaudithook(network_guard)
    database = Database(isolated_database_url)
    imported = False
    recording = QuestionReplayTransport(inventory)
    try:
        await import_snapshot(database, snapshot)
        imported = True
        await revise_question_orchestration(
            database,
            RUN_ID,
            TASK_ID,
            apply=True,
            gap_leads=gap_leads if gap_leads is not None else [],
        )
        async with database.transaction() as session:
            run = await session.get(ResearchRun, RUN_ID)
            assert run is not None
            config = Configuration.model_validate(run.settings)
        test_settings = settings.model_copy(
            update={
                "database_url": isolated_database_url,
                "storage_dir": output / "documents",
                "artifact_dir": output / "artifacts",
            }
        )
        credentials = {
            p.api_key_env: "offline-question-not-a-live-key" for p in config.models.values()
        }
        credentials[config.search.api_key_env] = "offline-question-not-a-search-key"
        with patch.dict(os.environ, credentials):
            engine = Engine(
                database,
                test_settings,
                config,
                SyntheticWorker(),
                StructuredProvider(
                    config,
                    settings.prompt_dir,
                    transport=httpx.MockTransport(recording.model_response),
                ),
            )
            engine.documents = OverlayStore(output / "documents", settings.storage_dir)
            engine.artifacts = OverlayStore(output / "artifacts", settings.artifact_dir)
            engine.reports.store = engine.artifacts
            engine.search_client = TavilySearchClient(
                config.search.api_key_env, transport=httpx.MockTransport(recording.search_response)
            )
            engine.acquisition_retriever = SafeRetriever(
                transport=httpx.MockTransport(recording.document_response),
                resolver=recording.resolve,
            )
            first = await recover_acquisition(engine, RUN_ID, TASK_ID, apply=True, allow_paid=True)
            count_before_repeat = len(recording.model_calls), len(recording.search_calls)
            second = await recover_acquisition(engine, RUN_ID, TASK_ID, apply=True, allow_paid=True)
            final = await project_snapshot(database, PROJECT_ID)
            async with database.transaction() as session:
                assert config.acquisition.question_driven is not None
                resource_usage = await ResearchStageBudget(
                    config.acquisition.question_driven
                ).snapshot(
                    session,
                    project_id=PROJECT_ID,
                    run_id=RUN_ID,
                    task_id=TASK_ID,
                )
        historical_claims = {c["id"]: c for c in snapshot["claims"]}
        historical_evidence = {e["id"]: e for e in snapshot["evidence"]}
        for old in historical_claims.values():
            current = next(c for c in final["claims"] if c["id"] == old["id"])
            if current != old:
                raise AssertionError("Simulation changed an original agricultural claim record")
        for old in historical_evidence.values():
            current = next(e for e in final["evidence"] if e["id"] == old["id"])
            if current != old:
                raise AssertionError("Simulation changed an original evidence record or verdict")
        simulated = [c for c in final["claims"] if c["id"] not in historical_claims]
        if any(not c["text"].startswith(SIMULATION) for c in simulated):
            raise AssertionError("Unlabelled simulated research claim")
        for key in [
            "execution_history",
            "usage",
            "accounting_adjustments",
            "sources",
            "acquisition_documents",
        ]:
            latest = {row["id"]: row for row in final[key]}
            if any(latest[row["id"]] != row for row in snapshot[key]):
                raise AssertionError(f"Historical {key} record modified")
        passages = {p["id"]: p for p in final["source_passages"]}
        if any(passages[pid]["text"] is not None for pid in inventory["withheld_ids"]):
            raise AssertionError("Withheld source became accessible")
        task = next(t for t in final["tasks"] if t["id"] == str(TASK_ID))
        run = next(r for r in final["runs"] if r["id"] == str(RUN_ID))
        outcomes = [
            a
            for a in final["artifacts"]
            if a["run_id"] == str(RUN_ID)
            and a["task_id"] == str(TASK_ID)
            and a["kind"] == "acquisition_outcome"
        ]
        outcome = json.loads(
            engine.artifacts.read(
                PROJECT_ID, outcomes[-1]["location"], outcomes[-1]["content_hash"]
            )
        )
        (output / "OFFLINE-SIMULATION-report.md").write_text(
            "# OFFLINE SIMULATION, not research results\n\n" + outcome["report"]
        )
        report = {
            "validation_kind": SIMULATION,
            "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
            "retained_verified_evidence": len(before_verified),
            "historical_claim_classifications_preserved": len(historical_claims),
            "historical_evidence_classifications_preserved": len(historical_evidence),
            "available_passages": inventory["available_passages"],
            "permission_held_passages": inventory["permission_held_passages"],
            "withheld_passages": inventory["withheld_passages"],
            "pending_passages_at_start": inventory["pending_passages"],
            "model_dispatches_simulated": len(recording.model_calls),
            "search_dispatches_simulated": len(recording.search_calls),
            "model_schemas": dict(Counter(c["schema"] for c in recording.model_calls)),
            "stage_resources": resource_usage,
            "stage_limits": config.acquisition.question_driven.model_dump(mode="json")
            if config.acquisition.question_driven
            else None,
            "initial_schemas": [c["schema"] for c in recording.model_calls[:4]],
            "configured_gap_lead_keys": sorted({g["key"] for g in gap_leads or []}),
            "configured_gap_lead_rows": len(gap_leads or []),
            "initial_context_gap_lead_keys": sorted(
                {
                    g["key"]
                    for call in recording.model_calls[:4]
                    for g in call["context"].get("prior_gap_leads", [])
                }
            ),
            "question_context_max_chars": max(
                (
                    len(json.dumps(call["context"], ensure_ascii=False))
                    for call in recording.model_calls
                    if call["schema"] == "QuestionAssessment"
                ),
                default=0,
            ),
            "search_queries": [c["query"] for c in recording.search_calls],
            "searches_unique": len({c["query"] for c in recording.search_calls})
            == len(recording.search_calls),
            "new_simulated_claims": len(simulated),
            "selectively_processed_fixture_passages": len(recording.new_passages),
            "original_verification_attempts": recording.original_verification_attempts,
            "same_task_recovery": [first, second],
            "recovered_cache_no_repeated_provider_calls": count_before_repeat
            == (len(recording.model_calls), len(recording.search_calls)),
            "coverage": task["provenance"].get("acquisition_coverage"),
            "wave_preserved": run["wave"],
            "attempt_count_preserved": task["attempt_count"],
            "run_financial": next(
                (
                    b
                    for b in final["budgets"]
                    if b["scope"] == "run" and b["scope_id"] == str(RUN_ID)
                ),
                None,
            ),
            "historical_financial_records_preserved": True,
            "external_provider_requests": 0,
            "external_network_attempts_blocked": guard["blocked"],
            "report_characters": len(outcome["report"]),
        }
        (output / "question-driven-offline-validation.json").write_text(
            json.dumps(report, default=str, indent=2)
        )
        return report
    finally:
        if imported:
            await remove_snapshot(database)
        await database.close()
        guard["active"] = False
