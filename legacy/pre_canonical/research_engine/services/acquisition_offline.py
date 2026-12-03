"""Complete offline production-workflow validation at recorded HTTP boundaries.

No mocked agent.generate or imported worker main. The installed SDK, safe DNS/
redirect retriever and the real standalone GPTR writer all execute normally.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from research_engine.acquisition_config import SourcePermission
from research_engine.config import Settings, load_configuration
from research_engine.db.models import ResearchProject
from research_engine.db.session import Database
from research_engine.providers.openai import StructuredProvider
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever
from research_engine.services.search import TavilySearchClient
from research_engine.services.tasks import TaskRepository
from research_engine.workers.evidence_writer import GPTResearcherWriter
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine


class OfflineRecording:
    def __init__(self, recording: dict[str, Any]):
        self.data = recording
        self.model_calls: list[dict[str, Any]] = []
        self.searches: list[dict[str, Any]] = []
        self.fetches: list[str] = []
        self.writer_calls = 0
        self.fail_schema: str | None = None

    def query(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            **item,
            "requirement_ids": ["req-1", "completion"],
            "jurisdiction": self.data["jurisdiction"],
            "source_type": "original_standard",
            "preferred_domains": [],
            "restricted_domains": [],
        }

    def model_response(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        content = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        self.model_calls.append({"schema": name, "body": body, "context": content})
        if self.fail_schema == name:
            return httpx.Response(
                503,
                json={"error": {"message": "Recorded offline failure", "type": "server_error"}},
                request=request,
            )
        if name == "SearchPlan":
            value = {
                "queries": [self.query(q) for q in self.data["queries"]],
                "known_original_urls": ["http://127.0.0.1/blocked"],
                "languages": self.data["languages"],
                "jurisdictions": [self.data["jurisdiction"]],
                "rationale": "Recorded multilingual plan with a deliberate duplicate",
            }
        elif name == "SourceExtraction":
            claims = []
            for p in content["passages"]:
                if p["source"].get("origin") != "imported" and self.data["fact"] in p["text"]:
                    claims.append(
                        {
                            "text": self.data["fact"],
                            "kind": "direct",
                            "requirement_ids": ["req-1", "completion"],
                            "jurisdiction": self.data["jurisdiction"],
                            "time_period": "fixture period",
                            "units": "units per day",
                            "denominator": "one day",
                            "references": [
                                {
                                    "source_id": p["source_id"],
                                    "document_id": p["document_id"],
                                    "passage_id": p["passage_id"],
                                    "excerpt": self.data["fact"],
                                    "stance": "supporting",
                                }
                            ],
                        }
                    )
            value = {
                "claims": claims,
                "processed_passage_ids": [p["passage_id"] for p in content["passages"]],
                "passage_assessments": [
                    {
                        "passage_id": p["passage_id"],
                        "languages": ["en", "hu", "ro"] if "rögzített" in p["text"] else ["en"],
                        "material": True,
                        "rationale": "Recorded text language and complete processing",
                    }
                    for p in content["passages"]
                ],
                "unresolved_questions": [],
            }
        elif name == "PassageVerification":
            value = {
                "supported": True,
                "jurisdiction_matches": True,
                "scope_matches": True,
                "time_matches": True,
                "original_source": True,
                "rationale": "Exact recorded original passage supports the fixture claim",
            }
        elif name == "CoverageAssessment":
            req = next(iter(content["requirements"]))
            valid = [e for e in content["evidence"] if e["status"] == "verified"]
            sufficient = len({e["independence_group"] for e in valid}) >= 2
            value = {
                "requirements": [
                    {
                        "requirement_id": req,
                        "satisfied": sufficient,
                        "evidence_ids": [e["id"] for e in valid],
                        "rationale": "Two independent recorded originals"
                        if sufficient
                        else "Independent corroboration and Romanian disconfirmation search still missing",
                        "human_investigation_required": False,
                    }
                ],
                "gaps": [] if sufficient else ["missing independent corroboration"],
                "followup_queries": [] if sufficient else [self.query(self.data["followup"])],
                "additional_research_justified": not sufficient,
                "human_questions": [],
            }
        elif name == "Critique":
            value = {
                "gaps": [],
                "contradictions": [],
                "followups": [],
                "critical_blocker": False,
                "needs_human": False,
                "rationale": "Recorded offline quality check; no business recommendation",
            }
        elif name == "DecisionAnalysis":
            value = {"proposals": [], "rationale": "No business decisions in validation"}
        else:
            raise ValueError(f"Unexpected model schema during offline validation: {name}")
        response = {
            "id": f"chatcmpl-recorded-{len(self.model_calls)}",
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
                "prompt_tokens": 100,
                "completion_tokens": 40,
                "total_tokens": 140,
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
        }
        return httpx.Response(
            200,
            json=response,
            headers={"x-request-id": f"req_offline_{len(self.model_calls)}"},
            request=request,
        )

    def search_response(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.searches.append(body)
        index = 1 if body["language"] == "ro" else 0
        source = self.data["sources"][index]
        return httpx.Response(
            200,
            json={
                "request_id": f"offline-search-{len(self.searches)}",
                "usage": {"credits": 2},
                "results": [
                    {
                        "url": source["url"],
                        "title": source["title"],
                        "content": "Recorded original source lead",
                        "score": 1,
                    }
                ],
            },
            request=request,
        )

    async def resolve(self, *args: Any, **kwargs: Any) -> Any:
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    def document_response(self, request: httpx.Request) -> httpx.Response:
        host = request.headers["Host"]
        self.fetches.append(host)
        # The first useful fact is beyond the old 80k/15k/2k clipping boundaries.
        raw = (
            (
                ("Recorded neutral appendix text.\n" * 3600)
                if host.startswith("alpha")
                else "Recorded second original.\n"
            )
            + self.data["fact"]
            + "\nA rögzített szabvány napi 42 egység korlátot ír elő.\nStandardul înregistrat stabilește limita la 42 de unități pe zi.\n"
        )
        return httpx.Response(
            200, text=raw, headers={"content-type": "text/plain"}, request=request
        )

    def writer(self, config: Any) -> Any:
        recording = self

        class RecordedWriter:
            async def write(self, bundle: dict[str, Any]) -> Any:
                recording.writer_calls += 1
                text = (
                    "# Recorded offline synthesis\n\nVerified fixture findings:\n"
                    + "\n".join(f"- {e['excerpt']} [E:{e['id']}]" for e in bundle["evidence"])
                    + "\n\nUnsupported claims and unresolved questions: none in this controlled fixture."
                )
                response = {
                    "choices": [
                        {"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
                    ],
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 40,
                        "total_tokens": 140,
                        "completion_tokens_details": {"reasoning_tokens": 5},
                    },
                }
                return await GPTResearcherWriter(config, offline_response=response).write(bundle)

        return RecordedWriter()


def offline_configuration() -> Any:
    config = load_configuration(Path("config"), "balanced")
    config.research.timeout = 1800
    config.limits.max_seconds = 7200
    config.limits.max_waves = 1
    config.limits.max_tasks = 5
    config.limits.max_followups = 0
    config.workflow.require_human_review = False
    config.acquisition.scope.languages = ["en", "hu", "ro"]
    config.acquisition.scope.jurisdictions = ["Example jurisdiction"]
    config.acquisition.permissions = [
        SourcePermission(
            domain=f"{name}.example.org",
            full_document=True,
            passages=True,
            permission_basis="Owned deterministic offline recording; redistribution explicitly permitted",
            authority="primary",
            independence_group=f"fixture-{name}",
        )
        for name in ["alpha", "beta"]
    ]
    for p in config.models.values():
        p.api_key_env = "ARE_OFFLINE_MODEL_KEY"
        p.retries = 0
    return config


async def validate_offline(
    settings: Settings, output: Path, *, include_archived_reports: bool = True
) -> dict[str, Any]:
    from urllib.parse import urlsplit

    if urlsplit(settings.database_url.replace("+asyncpg", "")).hostname not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise ValueError("Offline validation permits only a local isolated database")
    if not any(w in settings.database_url.rsplit("/", 1)[-1].lower() for w in ["test", "offline"]):
        raise ValueError("Offline validation requires an explicitly isolated test/offline database")
    recording = OfflineRecording(
        json.loads(
            await asyncio.to_thread(Path("examples/offline-acquisition/recording.json").read_text)
        )
    )
    guard = {"active": True, "blocked_external_requests": 0}

    def network_guard(event: str, args: tuple[Any, ...]) -> None:
        if not guard["active"]:
            return
        if event == "socket.getaddrinfo" and str(args[0]) not in {"localhost", "127.0.0.1", "::1"}:
            guard["blocked_external_requests"] += 1
            raise RuntimeError("External DNS is forbidden during offline validation")
        if event in {"socket.connect", "socket.sendto"} and isinstance(args[1], tuple):
            if not ipaddress.ip_address(args[1][0]).is_loopback:
                guard["blocked_external_requests"] += 1
                raise RuntimeError("External network is forbidden during offline validation")

    sys.addaudithook(network_guard)
    config = offline_configuration()
    db = Database(settings.database_url)
    try:
        async with AsyncPostgresSaver.from_conn_string(settings.checkpoint_url) as saver:
            await saver.setup()
        documents = []
        if include_archived_reports:
            for name in ["market-research.md", "regulatory-research.md"]:
                path = Path("projects/agricultural-investment/results/latest") / name
                if path.is_file():
                    documents.append(str(path.resolve()))
        async with db.transaction() as session:
            project = ResearchProject(
                name=f"Offline evidence acquisition {uuid.uuid4()}",
                description="Recorded fixture validation only; no business evaluation",
                settings={
                    "document_ids": documents,
                    "offline_validation": True,
                    "research_config": {
                        "methodology": {
                            "instructions": "Search the exact question in English, Hungarian and Romanian; imported reports are unverified background, never independent facts."
                        },
                        "planning": {
                            "enabled": False,
                            "objectives_as_tasks": True,
                            "wave_planning": False,
                        },
                    },
                },
            )
            session.add(project)
            await session.flush()
            task, _ = await TaskRepository(session, project.id).add(
                recording.data["question"],
                estimated_cost=Decimal("4"),
                completion_criteria="Independently corroborate the recorded standard and investigate alternatives",
            )
            task.provenance = {
                "evidence_requirements": [
                    "Establish the exact operating limit from original independent records"
                ]
            }
        with patch.dict(
            os.environ,
            {
                "ARE_OFFLINE_MODEL_KEY": "offline-model-fixture-only",
                "ARE_OFFLINE_SEARCH_KEY": "offline-search-fixture-only",
            },
        ):
            engine = Engine(
                db,
                settings,
                config,
                SyntheticWorker(),
                StructuredProvider(config, transport=httpx.MockTransport(recording.model_response)),
            )
            engine.search_client = TavilySearchClient(
                "ARE_OFFLINE_SEARCH_KEY", transport=httpx.MockTransport(recording.search_response)
            )
            engine.acquisition_retriever = SafeRetriever(
                transport=httpx.MockTransport(recording.document_response),
                resolver=recording.resolve,
            )
            engine.evidence_writer = recording.writer(config)
            run = await engine.create_run(project.id, mode="live")
            await engine.invoke(run.id)
        snapshot = await project_snapshot(db, project.id)
        outcome = next(t for t in snapshot["tasks"] if t["id"] == str(task.id))
        assert outcome["status"] == "completed", outcome.get("error")
        assert len(recording.searches) == 3 and {q["language"] for q in recording.searches} == {
            "en",
            "hu",
            "ro",
        }
        assert len(recording.fetches) == 2 and recording.writer_calls == 1
        assert len([c for c in recording.model_calls if c["schema"] == "SourceExtraction"]) > 1
        assert len([e for e in snapshot["evidence"] if e["verification_status"] == "verified"]) == 2
        assert all(
            e["passage_id"] and e["provenance"]["acquisition_document_id"]
            for e in snapshot["evidence"]
        )
        assert all(Decimal(b["reserved"]) == 0 for b in snapshot["budgets"])
        assert not snapshot["decisions"]
        assert any(d["byte_size"] > 80000 for d in snapshot["acquisition_documents"])
        value = {
            "validation": "offline production workflow",
            "project_id": str(project.id),
            "run_id": str(run.id),
            "task_id": str(task.id),
            "status": outcome["status"],
            "search_dispatches": len(recording.searches),
            "languages": [q["language"] for q in recording.searches],
            "source_fetches": len(recording.fetches),
            "extraction_batches": sum(
                c["schema"] == "SourceExtraction" for c in recording.model_calls
            ),
            "verified_evidence": 2,
            "writer_subprocess_calls": recording.writer_calls,
            "curation_calls": 0,
            "archived_background_reports": documents,
            "business_decisions_approved": False,
            "external_provider_requests": 0,
            "network_guard_blocked_attempts": guard["blocked_external_requests"],
            "provider_interfaces": "Actual OpenAI SDK, HTTPX/Tavily transport, DNS-pinned SafeRetriever, standalone installed GPTR/LangChain writer",
            "financial_summary": snapshot["financial_summary"],
            "snapshot": snapshot,
        }
        await asyncio.to_thread(output.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(
            (output / "offline-investigation.json").write_text,
            json.dumps(value, indent=2, ensure_ascii=False),
        )
        return {k: v for k, v in value.items() if k != "snapshot"}
    finally:
        guard["active"] = False
        await db.close()
