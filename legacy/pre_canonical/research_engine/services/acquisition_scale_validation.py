"""Offline native validation using a hash-checked copy of the actual investigation.

The simulated provider never makes agricultural assertions: new claims are explicitly
technical simulation markers. No simulator may connect to an inference/search host.
All database writes require a separately named local test database; production is
only a read-only artifact source. The imported project is removed after validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import uuid
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from sqlalchemy import DateTime, Numeric, delete, insert
from sqlalchemy.engine import make_url

from research_engine.config import Configuration, Settings
from research_engine.db.models import Base, ResearchProject, ResearchRun
from research_engine.db.session import Database
from research_engine.providers.openai import StructuredProvider
from research_engine.services.documents import DocumentStore
from research_engine.services.reporting import EXPORTS, project_snapshot
from research_engine.services.source_authority import document_authority
from research_engine.workers.synthetic import SyntheticWorker

PROJECT_ID = uuid.UUID("d17312c7-b359-4d68-84b3-2a324bde786d")
RUN_ID = uuid.UUID("7b3a56db-59d6-42cf-b35d-a9bf68ebdd11")
TASK_ID = uuid.UUID("7de98f85-4bce-4a31-9e06-782ca90579e9")
SIMULATION = "OFFLINE SIMULATION — not an agricultural research finding"


class OverlayStore(DocumentStore):
    """New artifacts go to a private directory; historical originals stay read-only."""

    def __init__(self, root: Path, original: Path):
        super().__init__(root)
        self.original = DocumentStore(original)

    def read(self, project_id: uuid.UUID, location: str, expected_hash: str) -> bytes:
        resolved = Path(location).resolve()
        if resolved.is_relative_to(self.root):
            return super().read(project_id, location, expected_hash)
        return self.original.read(project_id, location, expected_hash)


def validate_test_target(settings: Settings, database_url: str) -> None:
    target, production = make_url(database_url), make_url(settings.database_url)
    if (
        target.host not in {"127.0.0.1", "localhost", "::1"}
        or target.port != 55433
        or "test" not in (target.database or "")
        or (target.host, target.port, target.database)
        == (production.host, production.port, production.database)
    ):
        raise ValueError(
            "Production-scale simulation requires the isolated local 55433 test database"
        )


def _converted(table: Any, value: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for column in table.columns:
        if column.name not in value:
            continue
        item = value[column.name]
        if item is not None:
            if isinstance(column.type, DateTime):
                item = datetime.fromisoformat(item)
            elif isinstance(column.type, Numeric):
                item = Decimal(str(item))
            else:
                try:
                    if column.type.python_type is uuid.UUID:
                        item = uuid.UUID(item)
                except (AttributeError, NotImplementedError):
                    pass
        result[column.name] = item
    return result


async def import_snapshot(database: Database, snapshot: dict[str, Any]) -> None:
    """Import IDs and financial history verbatim into the already-isolated database."""
    mapped = {model.__table__.name: snapshot[key] for key, model in EXPORTS.items()}
    mapped["projects"] = [snapshot["project"]]
    async with database.transaction() as session:
        if await session.get(ResearchProject, PROJECT_ID):
            raise ValueError(
                "Isolated corpus project already exists; refuse to replace existing rows"
            )
        for table in Base.metadata.sorted_tables:
            rows = mapped.get(table.name, [])
            # Self-referential task parents are created earlier in the saved history.
            for offset in range(0, len(rows), 100):
                values = [_converted(table, row) for row in rows[offset : offset + 100]]
                if values:
                    await session.execute(insert(table).values(values))
        project = await session.get(ResearchProject, PROJECT_ID)
        assert project
        project.name = f"OFFLINE SIMULATION copy — {project.name}"
        project.provenance = {**project.provenance, "offline_simulation": True}


async def remove_snapshot(database: Database) -> None:
    async with database.transaction() as session:
        # Task self-FKs require removing children in reverse chronological order.
        for table in reversed(Base.metadata.sorted_tables):
            if "project_id" in table.c:
                await session.execute(delete(table).where(table.c.project_id == PROJECT_ID))
        await session.execute(delete(ResearchProject).where(ResearchProject.id == PROJECT_ID))


def corpus_inventory(snapshot: dict[str, Any]) -> dict[str, Any]:
    operations = [
        r
        for r in snapshot["execution_history"]
        if r["run_id"] == str(RUN_ID) and r["task_id"] == str(TASK_ID)
    ]
    document_ids = {
        r["output"].get("document_id")
        for r in operations
        if r["agent"] == "acquisition_fetch" and r["output"]
    }
    passages = [
        r for r in snapshot["source_passages"] if r["acquisition_document_id"] in document_ids
    ]
    processed = {
        i
        for r in operations
        if r["agent"] == "acquisition_extractor" and r["status"] == "completed"
        for i in r["output"].get("processed_passage_ids", [])
    }
    processed.update(
        row["id"]
        for row in passages
        if any(
            key.startswith(f"{RUN_ID}:{TASK_ID}:") and state.get("status") == "complete"
            for key, state in row["provenance"].get("processing_v2_by_scope", {}).items()
        )
    )
    available = [r for r in passages if r["text"] is not None]
    for passage in available:
        if hashlib.sha256(passage["text"].encode()).hexdigest() != passage["content_hash"]:
            raise ValueError("Actual retained corpus hash mismatch")
    sources = {r["id"]: SimpleNamespace(**r) for r in snapshot["sources"]}
    docs = [
        SimpleNamespace(**r) for r in snapshot["acquisition_documents"] if r["id"] in document_ids
    ]
    original_rows = [SimpleNamespace(**row) for row in passages]
    held_documents = {
        d.id
        for d in docs
        if document_authority(sources[d.source_id], d, original_rows)[
            "policy_scope_review_required"
        ]
    }
    held = [r for r in available if r["acquisition_document_id"] in held_documents]
    permitted = [r for r in available if r["acquisition_document_id"] not in held_documents]
    permitted_processed = processed & {r["id"] for r in permitted}
    return {
        "registered_passages": len(passages),
        "available_passages": len(available),
        "previously_processed": len(processed),
        "pending_passages": len(permitted) - len(permitted_processed),
        "permission_held_passages": len(held),
        "processable_passages": len(permitted),
        "permission_held_ids": sorted(r["id"] for r in held),
        "withheld_passages": sum(p["text"] is None for p in passages),
        "available_ids": sorted(r["id"] for r in available),
        "withheld_ids": sorted(r["id"] for r in passages if r["text"] is None),
        "pending_ids": sorted(r["id"] for r in permitted if r["id"] not in processed),
    }


class SimulatedProductionTransport:
    """Imperfect, dense, multilingual responses; never substitutes business findings."""

    def __init__(
        self, inventory: dict[str, Any], *, claim_stride: int = 1, followup_recovery: bool = False
    ):
        self.inventory = inventory
        self.claim_stride = claim_stride
        self.followup_recovery = followup_recovery
        self.search_failed_once = False
        self.model_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.extraction_passages: set[str] = set()
        self.verdict_ids: set[str] = set()
        self.scenarios: Counter[str] = Counter()
        self._bad_reference = False
        self._overflow = False
        self._bad_verdict = False
        self._bad_report = False
        self._followup = False

    def _assert_available(self, context: dict[str, Any]) -> None:
        rows = context.get("passages", [])
        if isinstance(rows, dict):
            rows = [{**row, "passage_id": key} for key, row in rows.items()]
        for row in rows:
            if isinstance(row, dict) and row.get("passage_id"):
                if row["passage_id"] in self.inventory["withheld_ids"]:
                    raise AssertionError("Withheld passage reached simulated provider")
                if row["passage_id"] in self.inventory["permission_held_ids"]:
                    raise AssertionError("Permission-held passage reached simulated provider")
                if row.get("text") is None:
                    raise AssertionError("Unavailable original reached simulated provider")

    def model_response(self, request: httpx.Request) -> httpx.Response:
        if request.url.host not in {"api.openai.com", "openrouter.ai"}:
            raise AssertionError("Unexpected simulated model destination")
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        context = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        self._assert_available(context)
        self.model_calls.append(
            {"schema": name, "context_chars": len(json.dumps(context, ensure_ascii=False))}
        )
        value = self.value(name, context)
        # Usage scales with real packed requests and returned structured content.
        input_tokens = math.ceil(len(request.content) / 3.5)
        output_tokens = math.ceil(len(json.dumps(value, ensure_ascii=False)) / 3.5) + 180
        return httpx.Response(
            200,
            headers={"x-request-id": f"req_offline_scale_{len(self.model_calls)}"},
            json={
                "id": f"chatcmpl-offline-scale-{len(self.model_calls)}",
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
                    "completion_tokens_details": {"reasoning_tokens": 180},
                },
            },
            request=request,
        )

    def value(self, name: str, context: dict[str, Any]) -> dict[str, Any]:
        if name == "ExtractionChoices":
            rows = context["passages"]
            jurisdiction = context.get("scope_jurisdictions", ["Hungary"])
            requirements = list(context["requirements"])
            claims = []
            outcomes = []
            for i, row in enumerate(rows):
                pid = row["passage_id"]
                self.extraction_passages.add(pid)
                claims.append(
                    {
                        "text": f"{SIMULATION}: retained passage {pid} exercises native extraction and verification.",
                        "kind": "direct",
                        "requirement_ids": requirements,
                        "applicable_jurisdictions": jurisdiction,
                        "legal_origin": None,
                        "time_period": "offline validation fixture",
                        "units": None,
                        "denominator": None,
                        "references": [{"passage_id": pid, "stance": "supporting"}],
                    }
                )
                if i % self.claim_stride:
                    claims.pop()
                outcomes.append(
                    {
                        "passage_id": pid,
                        "languages": [["hu"], ["ro"], ["en"]][i % 3],
                        "material": True,
                        "status": "complete",
                        "rationale": "Clearly simulated language/material assessment; no live factual judgment",
                    }
                )
            if not self._bad_reference and len(claims) > 1:
                self._bad_reference = True
                claims[-1]["references"][0]["passage_id"] = "offline-invalid-reference"
                self.scenarios["mixed_valid_invalid_reference"] += 1
            elif not self._overflow and len(rows) > 1:
                self._overflow = True
                outcomes[-1]["status"] = "incomplete"
                self.scenarios["overflow_and_incomplete"] += 1
                return {
                    "claims": claims[:-1],
                    "passages": outcomes,
                    "overflow": True,
                    "unresolved_questions": [],
                }
            return {
                "claims": claims,
                "passages": outcomes,
                "overflow": False,
                "unresolved_questions": [],
            }
        if name == "VerificationChoices":
            verdicts = []
            for row in context["evidence"]:
                eid = row["evidence_id"]
                self.verdict_ids.add(eid)
                synthetic = SIMULATION in row["claim"]["text"]
                supported = (
                    synthetic and int(hashlib.sha256(eid.encode()).hexdigest()[:4], 16) % 5 != 0
                )
                verdicts.append(
                    {
                        "evidence_id": eid,
                        "supported": supported,
                        "jurisdiction_matches": synthetic,
                        "scope_matches": synthetic,
                        "time_matches": synthetic,
                        "original_source": synthetic,
                        "rationale": "OFFLINE SIMULATION verdict only; not validation of any agricultural proposition",
                        "applicable_jurisdictions": row.get(
                            "applicable_jurisdictions", ["Hungary"]
                        ),
                    }
                )
                if not supported:
                    self.scenarios["negative_independent_verdict"] += 1
            if not self._bad_verdict and len(verdicts) > 1:
                self._bad_verdict = True
                verdicts[-1]["evidence_id"] = "offline-invalid-evidence-id"
                self.scenarios["invalid_verification_reference"] += 1
            return {"verdicts": verdicts}
        if name == "FactualReview":
            return {
                "processed_claim_ids": [r["id"] for r in context["claims"]],
                "gaps": [],
                "contradictions": [],
                "inspect_evidence_ids": [],
                "critical_blocker": False,
                "needs_human": False,
                "rationale": "OFFLINE SIMULATION factual review; original agricultural conclusions are not approved",
            }
        if name == "CoverageReview":
            followups = []
            if (
                self.followup_recovery
                and context.get("final_merge")
                and context["requirement_id"] == "req-1"
                and set(self.inventory["pending_ids"]) <= self.extraction_passages
            ):
                followups = [
                    {
                        "query": "OFFLINE SIMULATION pending follow-up recovery test",
                        "requirement_ids": ["req-1"],
                        "language": context["scope"]["languages"][0],
                        "jurisdiction": context["scope"]["jurisdictions"][0],
                        "source_type": "original",
                        "intent": "disconfirm",
                        "preferred_domains": [],
                        "restricted_domains": [],
                    }
                ]
                self.scenarios["persistent_followup_queue"] += 1
            return {
                "requirement_id": context["requirement_id"],
                "covered_input_ids": [r["id"] for r in context["inputs"]],
                "satisfied": False,
                "evidence_ids": [],
                "gaps": [
                    "OFFLINE SIMULATION cannot establish genuine agricultural research coverage"
                ],
                # This simulator must exercise the whole permitted pending
                # corpus before stopping. It still truthfully declares coverage
                # unresolved; it does not ask humans to halt local processing.
                "human_questions": [],
                "followup_queries": followups,
                "additional_research_justified": bool(followups),
                "rationale": "Honest partial classification in an isolated simulation",
            }
        if name == "ReportSection":
            statements = []
            for row in context["claims"]:
                statements.append(
                    {
                        "claim_id": row["id"],
                        "evidence_ids": [e["id"] for e in row["evidence"]],
                        "classification": row["required_classification"],
                    }
                )
            if not self._bad_report and statements:
                self._bad_report = True
                statements[0]["evidence_ids"] = ["offline-invalid-report-evidence"]
                self.scenarios["invalid_report_citation"] += 1
            return {
                "title": "OFFLINE SIMULATION — technical validation only",
                "statements": statements,
            }
        raise AssertionError(f"Unexpected production schema {name}")

    def search_response(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "api.tavily.com":
            raise AssertionError("Unexpected simulated search destination")
        self.search_calls.append(json.loads(request.content))
        results = []
        if self.followup_recovery and not self.search_failed_once:
            self.search_failed_once = True
            self.scenarios["followup_response_failure_with_complete_credit_receipt"] += 1
            results = [
                {
                    "url": "https://offline-fixture.invalid/not-fetched",
                    "score": "invalid simulated score",
                }
            ]
        return httpx.Response(
            200,
            json={
                "request_id": f"offline-scale-search-{len(self.search_calls)}",
                "results": results,
                "usage": {"credits": 2},
            },
            request=request,
        )


async def validate_actual_corpus(
    settings: Settings,
    isolated_database_url: str,
    snapshot_path: Path,
    output: Path,
    *,
    claim_stride: int = 1,
    followup_recovery: bool = False,
) -> dict[str, Any]:
    """Execute native recovery only in an isolated corpus copy, then delete the copy."""
    import ipaddress
    import sys
    from unittest.mock import patch

    from research_engine.services.acquisition_recovery import recover_acquisition
    from research_engine.services.processing_revision import revise_processing
    from research_engine.services.search import TavilySearchClient
    from research_engine.workflow.engine import Engine

    validate_test_target(settings, isolated_database_url)
    snapshot_bytes = await asyncio.to_thread(snapshot_path.read_bytes)
    snapshot = json.loads(snapshot_bytes)
    if snapshot["project"]["id"] != str(PROJECT_ID):
        raise ValueError("The actual approved investigation snapshot is required")
    inventory = corpus_inventory(snapshot)
    if (
        inventory["available_passages"],
        inventory["withheld_passages"],
        inventory["permission_held_passages"],
    ) != (583, 597, 95):
        raise ValueError(
            "Actual production corpus changed; review its current inventory before validation"
        )
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=True)
    guard: dict[str, Any] = {"active": True, "blocked": []}

    def network_guard(event: str, args: tuple[Any, ...]) -> None:
        if not guard["active"]:
            return
        if event == "socket.getaddrinfo":
            host = str(args[0])
            if host not in {"localhost", "127.0.0.1", "::1"}:
                guard["blocked"].append(event)
                raise RuntimeError("External DNS forbidden in production-scale offline validation")
        if event in {"socket.connect", "socket.sendto"} and isinstance(args[1], tuple):
            if not ipaddress.ip_address(args[1][0]).is_loopback:
                guard["blocked"].append(event)
                raise RuntimeError(
                    "External sockets forbidden in production-scale offline validation"
                )

    sys.addaudithook(network_guard)
    database = Database(isolated_database_url)
    imported = False
    recording = SimulatedProductionTransport(
        inventory, claim_stride=claim_stride, followup_recovery=followup_recovery
    )
    try:
        await import_snapshot(database, snapshot)
        imported = True
        await revise_processing(database, RUN_ID, TASK_ID, apply=True, output_tokens=8192)
        async with database.transaction() as session:
            run = await session.get(ResearchRun, RUN_ID)
            assert run
            config = Configuration.model_validate(run.settings)
        test_settings = settings.model_copy(
            update={
                "database_url": isolated_database_url,
                "storage_dir": output / "originals",
                "artifact_dir": output / "artifacts",
            }
        )
        key_values = {
            profile.api_key_env: "offline-scale-not-a-live-credential"
            for profile in config.models.values()
        }
        key_values[config.search.api_key_env] = "offline-scale-search-not-live"
        with patch.dict(os.environ, key_values):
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
            engine.documents = OverlayStore(output / "originals", settings.storage_dir)
            engine.artifacts = OverlayStore(output / "artifacts", settings.artifact_dir)
            engine.reports.store = engine.artifacts
            engine.search_client = TavilySearchClient(
                config.search.api_key_env, transport=httpx.MockTransport(recording.search_response)
            )
            result = await recover_acquisition(engine, RUN_ID, TASK_ID, apply=True, allow_paid=True)
            first_result = result
            if followup_recovery:
                before_retry = await project_snapshot(database, PROJECT_ID)
                result = await recover_acquisition(
                    engine, RUN_ID, TASK_ID, apply=True, allow_paid=True
                )
                recording.scenarios["same_task_stage_recovery"] += 1
                new_ops = await project_snapshot(database, PROJECT_ID)
                initial_v2 = {
                    o["id"]: o
                    for o in before_retry["execution_history"]
                    if o["status"] == "completed"
                    and (
                        ":extract-v2:" in o["operation_key"] or ":verify-v2:" in o["operation_key"]
                    )
                }
                latest_ops = {o["id"]: o for o in new_ops["execution_history"]}
                assert all(latest_ops[i] == o for i, o in initial_v2.items())
                recording.scenarios["completed_v2_extraction_verification_reused"] = len(initial_v2)
            after = await project_snapshot(database, PROJECT_ID)
        original_claim_ids = {c["id"] for c in snapshot["claims"]}
        task_claims = [c for c in after["claims"] if c["task_id"] == str(TASK_ID)]
        simulated_claims = [c for c in task_claims if c["id"] not in original_claim_ids]
        if any(not c["text"].startswith(SIMULATION) for c in simulated_claims):
            raise AssertionError("Simulator generated an unlabelled purported research finding")
        original_actual_claims = [c for c in task_claims if c["id"] in original_claim_ids]
        if any(c["status"] == "supported" for c in original_actual_claims):
            raise AssertionError("Simulation promoted an actual agricultural claim")
        passages = {p["id"]: p for p in after["source_passages"]}
        if any(passages[i]["text"] is not None for i in inventory["withheld_ids"]):
            raise AssertionError("Withheld original text became available")
        for evidence in after["evidence"]:
            if evidence.get("passage_id") in inventory["withheld_ids"]:
                raise AssertionError("Withheld passage was used as supporting evidence")
        completed_before = {
            e["id"]: e
            for e in snapshot["execution_history"]
            if e["status"] == "completed" and e["run_id"] == str(RUN_ID)
        }
        completed_after = {e["id"]: e for e in after["execution_history"]}
        if any(completed_after[i] != old for i, old in completed_before.items()):
            raise AssertionError(
                "Completed historical operation was changed by simulation recovery"
            )
        historical_run_ops = [
            o for o in snapshot["execution_history"] if o["run_id"] == str(RUN_ID)
        ]
        if any(completed_after[o["id"]] != o for o in historical_run_ops):
            raise AssertionError("Historical failed/completed execution record was modified")
        rejected_outputs = [
            o["output"]
            for o in historical_run_ops
            if o["status"] == "failed" and o.get("output", {}).get("rejected")
        ]
        for rejected in rejected_outputs:
            engine.artifacts.read(PROJECT_ID, rejected["location"], rejected["content_hash"])
        original_usage = {u["id"]: u for u in snapshot["usage"]}
        after_usage = {u["id"]: u for u in after["usage"]}
        if any(after_usage[i] != old for i, old in original_usage.items()):
            raise AssertionError("Historical financial ledger was modified")
        outcomes = [
            a
            for a in after["artifacts"]
            if a["run_id"] == str(RUN_ID)
            and a["task_id"] == str(TASK_ID)
            and a["kind"] == "acquisition_outcome"
        ]
        outcome = outcomes[-1]
        saved_outcome = json.loads(
            engine.artifacts.read(PROJECT_ID, outcome["location"], outcome["content_hash"])
        )
        narrative = saved_outcome["report"]
        if not narrative or any(c["text"] not in narrative for c in task_claims):
            raise AssertionError("Partial/complete report omitted a persisted claim")
        await asyncio.to_thread(
            (output / "offline-report.txt").write_text,
            "OFFLINE SIMULATION — NOT RESEARCH RESULTS\n\n" + narrative,
        )
        task_usage = [
            u for u in after["usage"] if u["run_id"] == str(RUN_ID) and u["task_id"] == str(TASK_ID)
        ]
        charged = [
            key for u in task_usage for key in u["details"].get("charged_operation_keys", [])
        ]
        if len(charged) != len(set(charged)):
            raise AssertionError("A recovered provider operation was charged twice")
        target_task = next(t for t in after["tasks"] if t["id"] == str(TASK_ID))
        target_run = next(r for r in after["runs"] if r["id"] == str(RUN_ID))
        report = {
            "validation_kind": "ISOLATED OFFLINE SIMULATION — never genuine agricultural research",
            "simulated_claim_stride": claim_stride,
            "source_snapshot_sha256": hashlib.sha256(snapshot_bytes).hexdigest(),
            "database_isolation": "local test database 55433; simulation project deleted after export",
            "external_provider_requests": 0,
            "external_network_attempts_blocked": guard["blocked"],
            "available_passages": inventory["available_passages"],
            "processable_passages": inventory["processable_passages"],
            "permission_held_passages": inventory["permission_held_passages"],
            "pending_passages_at_start": inventory["pending_passages"],
            "withheld_passages": inventory["withheld_passages"],
            "pending_passages_seen_by_native_extraction": len(
                recording.extraction_passages.intersection(inventory["pending_ids"])
            ),
            "model_dispatches_simulated": len(recording.model_calls),
            "search_dispatches_simulated": len(recording.search_calls),
            "scenarios": dict(recording.scenarios),
            "simulated_claims": len(simulated_claims),
            "simulated_claim_statuses": dict(Counter(c["status"] for c in simulated_claims)),
            "original_agricultural_claims_promoted": 0,
            "all_persisted_claims_in_report": True,
            "provider_operation_charge_keys_unique": True,
            "usable_report_characters": len(narrative),
            "historical_completed_operations_preserved": len(completed_before),
            "historical_failed_operations_preserved": sum(
                o["status"] == "failed" for o in historical_run_ops
            ),
            "original_rejected_outputs_hash_validated": len(rejected_outputs),
            "historical_ledger_preserved": True,
            "task_status": target_task["status"],
            "coverage": target_task["provenance"].get("acquisition_coverage"),
            "wave_preserved": target_run["wave"],
            "attempt_preserved": target_task["attempt_count"],
            "recovery_summary": result,
            "first_recovery_summary": first_result,
            "financial_summary": after["financial_summary"],
            "model_context_max_chars": max(
                (r["context_chars"] for r in recording.model_calls), default=0
            ),
            "model_schemas": dict(Counter(r["schema"] for r in recording.model_calls)),
        }
        await asyncio.to_thread(
            (output / "production-scale-validation.json").write_text,
            json.dumps(report, indent=2, default=str),
        )
        return report
    finally:
        if imported:
            await remove_snapshot(database)
        await database.close()
        guard["active"] = False
