"""Replay the clean acceptance corpus only in an explicitly isolated PostgreSQL clone.

The operation and document stores, controller, provider adapter, validators and
financial guards are real. Only HTTP responses are simulated. All database
writes stay inside a rolled-back outer transaction; new objects go to tmp_path.
"""

import json
import os
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_canonical_operations import response

from research_engine.agents.acquisition import InvestigationInput
from research_engine.config import Configuration
from research_engine.db.models import (
    AgentExecution,
    Artifact,
    AuditEvent,
    ResearchRun,
    ResearchTask,
)
from research_engine.db.session import Database
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import StructuredProvider
from research_engine.services import answers
from research_engine.services.accounting import combine, execution_components
from research_engine.services.acquisition import EvidenceAcquisition
from research_engine.services.acquisition_resources import ResearchStageBudget
from research_engine.services.documents import DocumentStore
from research_engine.services.research_exports import export_research_run
from research_engine.workflow.engine import Engine

PROJECT_STORAGE = Path(__file__).resolve().parents[1] / "projects"
RUN = uuid.UUID("52eb4365-5b50-4e2e-abe6-0fba59a6af44")
TASK = uuid.UUID("e550e048-6443-4064-b54c-a8a3d2c7e371")
PROJECT = uuid.UUID("fe8bdb00-16b7-4d4a-baee-887dcc969364")
OPPOSING_ONLY = "f5aa821b-e132-4a06-9c2f-a4b8df1549e1"


@pytest.fixture
async def corpus(database, tmp_path, monkeypatch):
    # A clone must be deliberately selected. Never reopen a production task.
    if os.getenv(
        "ARE_M3_OFFLINE_CLONE"
    ) != database.engine.url.database or not database.engine.url.database.startswith("m3_offline_"):
        pytest.skip("Requires an explicitly selected offline clone of the clean M3 run")
    from research_engine.config import Settings

    async def external_http_forbidden(*args, **kwargs):
        pytest.fail("External HTTP forbidden during historical replay")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", external_http_forbidden)
    original = DocumentStore(PROJECT_STORAGE)
    async with database.engine.connect() as conn, conn.begin() as outer:
        monkeypatch.setattr(
            database,
            "sessions",
            async_sessionmaker(
                conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            ),
        )
        async with database.transaction() as s:
            run = await s.get(ResearchRun, RUN)
            assert run and run.project_id == PROJECT and run.status == "review"
            task = await s.get(ResearchTask, TASK)
            assert task.status == "blocked"
            snapshot = await s.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == RUN, AgentExecution.agent == "acquisition_snapshot"
                )
            )
        config = Configuration.model_validate(run.settings)
        transport_calls = []
        writer_claims = set()
        mode = {"writer": "mixed"}

        def transport(request):
            envelope = json.loads(request.content)
            body = json.loads(envelope["messages"][-1]["content"].split("\n", 1)[1])
            schema = envelope["response_format"]["json_schema"]["name"]
            transport_calls.append(schema)
            if schema == "ResearchNarrative":
                writer_claims.update(
                    row["id"] for row in body["claims"] if row["classification"] == "verified_fact"
                )
                if mode["writer"] == "fail":
                    return response(request, status=400)
                fact = next(
                    (r for r in body["claims"] if r["classification"] == "verified_fact"), None
                )
                statements = [
                    {
                        "text": "Simulated invalid affirmative use of an opposing-only premise",
                        "evidence_ids": ["eeec6e89-3b2f-4e1b-ae0c-d9a6b3b8a94d"],
                        "classification": "verified_fact",
                        "qualifications": [],
                    }
                ]
                if fact:
                    statements.append(
                        {
                            "text": fact["text"],
                            "evidence_ids": [fact["evidence"][0]["id"]],
                            "classification": "verified_fact",
                            "qualifications": [
                                "Simulated writer selecting an already verified premise."
                            ],
                        }
                    )
                return response(
                    request,
                    {
                        "sections": [
                            {
                                "title": "Offline replay",
                                "requirement_ids": list(body["requirements"]),
                                "statements": statements,
                            }
                        ]
                    },
                )
            if schema == "FactualReview":
                return response(request, status=400)
            if schema == "ExtractionChoices":
                return response(
                    request,
                    {
                        "claims": [],
                        "passages": [
                            {
                                "passage_id": p["passage_id"],
                                "languages": ["en"],
                                "material": True,
                                "status": "incomplete",
                                "rationale": "Offline scheduling replay only",
                            }
                            for p in body["passages"]
                        ],
                        "overflow": False,
                        "unresolved_questions": [],
                    },
                )
            if schema == "VerificationChoices":
                return response(request, status=400)
            raise AssertionError(f"Unexpected external request for {schema}")

        cfg_settings = Settings(storage_dir=tmp_path, artifact_dir=tmp_path)
        # No provider credentials are needed for MockTransport.
        for profile in config.models.values():
            monkeypatch.setenv(profile.api_key_env, "offline-invalid")
        engine = Engine(
            database,
            cfg_settings,
            config,
            StructuredProvider(config, transport=httpx.MockTransport(transport)),
        )
        # Immutable historical references still name the original root. Both reads
        # use DocumentStore's scope and hash checks. Writes use its real temp store.
        private_read = engine.artifacts.read

        def read(project, location, digest):
            if Path(location).is_relative_to(original.root):
                return original.read(project, location, digest)
            return private_read(project, location, digest)

        monkeypatch.setattr(engine.artifacts, "read", read)
        c = EvidenceAcquisition(engine, PROJECT, RUN, TASK)
        c.apply_inputs(InvestigationInput.model_validate(snapshot.output))
        await c.restore()
        yield c, run, task, transport_calls, writer_claims, mode
        await outer.rollback()


async def test_clean_m3_durable_settlement_and_export(corpus, tmp_path):
    c, run, _, calls, _, _ = corpus
    async with c.engine.db.transaction() as session:
        ops = list(
            await session.scalars(select(AgentExecution).where(AgentExecution.run_id == RUN))
        )
        budget = ResearchStageBudget(c.config.question_driven)
        snapshot = await budget.snapshot(session, project_id=PROJECT, run_id=RUN, task_id=TASK)
        assert sum(s["model_calls"] + s["search_calls"] for s in snapshot["stages"].values()) == 102
        for _ in range(2):
            cost = combine([(await execution_components(session, op))[0] for op in ops])
            assert round(cost.token_estimated + cost.search_estimated, 7) == Decimal("0.6750777")
            assert not cost.unknown_components
        for op in ops:
            unpaid, unbounded = await execution_components(session, op, unsettled_only=True)
            assert not unpaid.exposure and not unbounded
    read_db = Database(c.engine.db.engine.url.render_as_string(hide_password=False))
    try:
        exported = Path(
            await export_research_run(read_db, c.engine.settings, RUN, tmp_path / "export")
        )
    finally:
        await read_db.close()
    receipts = json.loads((exported / "technical/operation-receipts.json").read_text())
    assert sum(len(op["usage_receipts"]) for op in receipts) == 102
    assert len({i for op in receipts for i in op["dispatch_ids"]}) == 102
    assert not any(op["missing_receipt_dispatch_ids"] for op in receipts)
    assert len({r["request_id"] for op in receipts for r in op["usage_receipts"]}) == 102
    ledger = json.loads((exported / "technical/expenditure-and-budget.json").read_text())
    assert Decimal(ledger["project_financial_summary"]["available_scheduling_budget"]) == Decimal(
        "1.338739"
    )
    assert not calls


@pytest.mark.parametrize("writer", ["mixed", "fail"])
async def test_clean_m3_terminal_checkpoint_to_real_persisted_report(corpus, writer):
    c, run, task, calls, writer_claims, mode = corpus
    mode["writer"] = writer
    rows, _ = await answers._records(c)
    prepared = await answers.prepare_synthesis(c, {}, rows=rows)
    verified = {
        row["id"] for row in prepared["records"] if row["classification"] == "verified_fact"
    }
    assert len(rows) == 148 and len(verified) == 53
    assert any(r["claim_id"] == OPPOSING_ONLY for r in prepared["inventory"])
    # The historical store already contains the last acquisition round and 48
    # charged assessments. Resume from its actual checkpoint in the clone.
    pc = ProjectResearchConfig.model_validate(c.inputs["project_config"])
    outcome = await c.run(c.inputs["brief"], [], pc)
    assert not outcome.complete and not outcome.technical_failure, (
        outcome.coverage.get("gaps", [])[-2:],
        calls,
    )
    assert "ResearchNarrative" in calls and "QuestionAssessment" not in calls, calls
    if writer == "mixed":
        assert verified <= writer_claims, (len(writer_claims), calls)
    assert outcome.result.report
    async with c.engine.db.transaction() as s:
        updated = await s.get(ResearchTask, TASK)
        assert updated.provenance["acquisition_coverage"] == outcome.coverage
        artifacts = list(
            await s.scalars(
                select(Artifact)
                .where(
                    Artifact.run_id == RUN,
                    Artifact.kind.in_(["acquisition_outcome", "factual_research_synthesis"]),
                )
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        assert any(
            a.kind == "acquisition_outcome"
            and "report"
            not in json.loads(c.engine.artifacts.read(PROJECT, a.location, a.content_hash))
            for a in artifacts
        )
        final = next(a for a in artifacts if a.kind == "factual_research_synthesis")
        payload = json.loads(c.engine.artifacts.read(PROJECT, final.location, final.content_hash))
        assert (
            payload["report"] == outcome.result.report
            and payload["synthesis_status"] == "partial_consolidation"
        )
        represented = {
            i
            for section in payload["sections"]
            for item in section["statements"]
            for i in item["claim_ids"]
        }
        c.factual_synthesis = payload
        previous_calls = list(calls)
        assert await answers.render_answer_report(c, outcome.coverage) == payload["report"]
        assert calls == previous_calls
        assert "Simulated invalid affirmative" not in payload["report"]
        assert OPPOSING_ONLY not in represented
        assert OPPOSING_ONLY in {item["id"] for item in payload["unrepresented_findings"]}
        if writer == "fail":
            assert verified <= represented
        else:
            assert represented and payload["deferred_batches"]
        stale = {
            r["requirement_id"]
            for r in outcome.coverage["requirements"]
            if r.get("reassessment_incomplete")
        }
        assert {"req-2", "req-4"} <= stale
        assert outcome.coverage["stop_reason"] == "coverage_stage_budget_exhausted"
        assert any(d["stage"] == "criticism" for d in outcome.coverage["deferred_stages"])


async def test_recorded_coverage_dispatches_in_chronological_order(corpus):
    """Test actual successive input selections and responses, without asking a model."""
    c, _, _, calls, _, _ = corpus
    pc = ProjectResearchConfig.model_validate(c.inputs["project_config"])
    async with c.engine.db.transaction() as s:
        events = list(
            await s.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.project_id == PROJECT,
                    AuditEvent.run_id == RUN,
                    AuditEvent.actor == "acquisition_coverage",
                )
                .order_by(AuditEvent.created_at, AuditEvent.id)
            )
        )
        completed = {
            str(i)
            for i in await s.scalars(
                select(AgentExecution.id).where(
                    AgentExecution.run_id == RUN, AgentExecution.status == "completed"
                )
            )
        }

    def read(ref):
        return json.loads(c.engine.artifacts.read(PROJECT, ref["location"], ref["content_hash"]))

    latest = {
        e.details["execution_id"]: e.details["dispatch_id"]
        for e in events
        if e.event == "provider_response_received"
    }
    rows, _ = await answers._records(c)
    prepared, dispatched, prior = {}, {}, {}
    accepted = rejected = reused = 0
    for event in events:
        detail = event.details
        op = detail.get("execution_id")
        if event.event == "operation_request_prepared":
            prepared[op] = detail["request_artifact"]
        elif event.event == "provider_dispatch_started":
            dispatched[detail["dispatch_id"]] = prepared[op]
        elif event.event == "provider_response_received":
            if op not in completed or detail["dispatch_id"] != latest[op]:
                rejected += 1
                continue
            ctx = read(dispatched[detail["dispatch_id"]])["context"]
            actual = read(detail["response_artifact"])
            criterion, requirement = ctx["requirement_id"], ctx["requirement"]
            # Restrict the retained evidence to exactly what the historical physical
            # request supplied. Later passages cannot enter an earlier decision.
            visible = {e["id"] for row in ctx["support"] for e in row["evidence"]}
            projection = [
                {**row, "evidence": [e for e in row["evidence"] if e["id"] in visible]}
                for row in rows
                if any(e["id"] in visible for e in row["evidence"])
            ]
            eligible = {
                e["id"]
                for row in ctx["support"]
                for e in row["evidence"]
                if e["status"] == "verified" and e["stance"] == "supporting"
            }

            def basis(ids, criterion=criterion, requirement=requirement, projection=projection):
                return answers._assessment_basis(
                    criterion, requirement, sorted(ids), projection, pc, []
                )

            material = basis(eligible)
            if old := prior.get(criterion):
                reused += answers._reuse_assessment(
                    old, basis(old["supporting_evidence_ids"]), material, eligible
                )
            assert set(actual["supporting_evidence_ids"]) <= eligible
            prior[criterion] = {
                **actual,
                "assessment_basis": basis(actual["supporting_evidence_ids"]),
                "material_key": material,
            }
            accepted += 1
    assert (len(dispatched), accepted, rejected, reused) == (48, 41, 7, 7)
    assert len(prior) == 6 and not calls
