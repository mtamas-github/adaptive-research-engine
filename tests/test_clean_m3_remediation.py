"""Replay the clean acceptance corpus only in an explicitly isolated PostgreSQL clone.

The operation and document stores, controller, provider adapter, validators and
financial guards are real. Only HTTP responses are simulated. All database
writes stay inside a rolled-back outer transaction; new objects go to tmp_path.
"""

import json
import os
import uuid
from datetime import timedelta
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
async def corpus(database, tmp_path, monkeypatch, request):
    # A clone must be deliberately selected. Never reopen a production task.
    if os.getenv(
        "ARE_M3_OFFLINE_CLONE"
    ) != database.engine.url.database or not database.engine.url.database.startswith("m3_offline_"):
        pytest.skip("Requires an explicitly selected offline clone of the clean M3 run")
    from research_engine.config import Settings

    async def external_http_forbidden(*args, **kwargs):
        pytest.fail("External HTTP forbidden during historical replay")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", external_http_forbidden)
    project_id, run_id, task_id = getattr(request, "param", (PROJECT, RUN, TASK))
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
            run = await s.get(ResearchRun, run_id)
            assert run and run.project_id == project_id and run.status == "review"
            task = await s.get(ResearchTask, task_id)
            assert task.status == "blocked"
            snapshot = await s.scalar(
                select(AgentExecution).where(
                    AgentExecution.run_id == run_id, AgentExecution.agent == "acquisition_snapshot"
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
        monkeypatch.setattr(engine.documents, "read", read)
        c = EvidenceAcquisition(engine, project_id, run_id, task_id)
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


LATEST = tuple(
    map(
        uuid.UUID,
        (
            "9e0f52f8-bfc1-48c4-a64b-15b542fbb759",
            "278030e6-7ff8-443c-8818-7e8e6ab7ee00",
            "5479eace-3a41-43f4-9be3-83150e396213",
        ),
    )
)


@pytest.mark.parametrize("corpus", [LATEST], indirect=True)
@pytest.mark.parametrize("local_failure", [False, True], ids=["provider", "local-packing"])
async def test_latest_m3_optional_critic_cannot_veto_writer(corpus, monkeypatch, local_failure):
    from research_engine.services import acquisition

    c, run, task, calls, writer_claims, _ = corpus
    # Start at the saved closing assessment, before the production critic.
    async with c.engine.db.transaction() as s:
        checkpoint = await s.scalar(
            select(Artifact)
            .where(Artifact.run_id == run.id, Artifact.kind == "question_coverage_v2")
            .order_by(Artifact.created_at.desc())
            .limit(1)
        )
    coverage = json.loads(
        c.engine.artifacts.read(run.project_id, checkpoint.location, checkpoint.content_hash)
    )
    assert coverage["stop_reason"] == "coverage_stage_budget_exhausted"
    load_state = acquisition.load_question_state

    async def terminal_state(controller):
        state = await load_state(controller)
        state.update(coverage=coverage, pending_processing=[], queued_queries=[])
        return state

    async def saved_coverage(*args, **kwargs):
        return coverage

    monkeypatch.setattr(acquisition, "load_question_state", terminal_state)
    monkeypatch.setattr(answers, "assess_questions", saved_coverage)
    if local_failure:
        # Same records, actual 41,775-character singleton first. This exercises
        # the pre-dispatch branch even after packing stops at the first group.
        records = answers._records

        async def oversized_first(controller):
            rows, passages = await records(controller)
            rows.sort(key=lambda r: r["id"] != "68b2194d-22f4-47bf-8424-223c5d7fea59")
            return rows, passages

        monkeypatch.setattr(answers, "_records", oversized_first)
    pc = ProjectResearchConfig.model_validate(c.inputs["project_config"])
    outcome = await c.run(c.inputs["brief"], [], pc)
    deferred = [d for d in outcome.coverage["deferred_stages"] if d["stage"] == "criticism"]
    assert not outcome.technical_failure and not outcome.complete
    assert deferred[-1]["error_type"] == (
        "ApplicationContextError" if local_failure else "ProviderFailure"
    )
    assert calls.count("FactualReview") == (0 if local_failure else 1)
    assert "ResearchNarrative" in calls and set(calls) <= {"FactualReview", "ResearchNarrative"}
    assert outcome.result.report and writer_claims
    async with c.engine.db.transaction() as s:
        stored = await s.scalar(
            select(Artifact).where(
                Artifact.run_id == run.id, Artifact.kind == "factual_research_synthesis"
            )
        )
    assert (
        json.loads(c.engine.artifacts.read(run.project_id, stored.location, stored.content_hash))[
            "report"
        ]
        == outcome.result.report
    )


@pytest.mark.parametrize("corpus", [LATEST], indirect=True)
async def test_latest_redirect_requires_fetch_bound_version(corpus):
    from research_engine.db.models import Source
    from research_engine.services.document_text import ProvenanceViolation

    c, run, task, calls, *_ = corpus
    async with c.engine.db.transaction() as session:
        operation = await session.get(
            AgentExecution, uuid.UUID("a39d34eb-9cdc-4fc0-83d9-6f1adb9190b5")
        )
        source = await session.get(Source, uuid.UUID(operation.output["source_id"]))
        assert operation.output["document_id"] == "4747e715-4b70-4ff3-b172-48c67d295379"
        assert (
            source.provenance["redirects"][0] == "https://ksh.hu/stadat_files/mez/hu/mez0018.html"
        )
        assert operation.output["raw_content_hash"] == source.content_hash
        chain = [*source.provenance["redirects"], source.canonical_url]
        # A later observation of the same URL and hash cannot authorize this receipt.
        source.retrieved_at = operation.created_at - timedelta(seconds=1)
    with pytest.raises(ProvenanceViolation, match="document identity"):
        await c.restore()
    # New receipts carry their own fetch-specific chain even after another fetch.
    async with c.engine.db.transaction() as session:
        operation = await session.get(AgentExecution, operation.id)
        operation.output = {**operation.output, "diagnostics": {"redirect_chain": chain}}
    await c.restore()
    async with c.engine.db.transaction() as session:
        operation = await session.get(AgentExecution, operation.id)
        operation.output = {
            **operation.output,
            "diagnostics": {"redirect_chain": [chain[-1], chain[-1]]},
        }
    with pytest.raises(ProvenanceViolation, match="Redirect chain"):
        await c.restore()
    assert not calls


@pytest.mark.parametrize("corpus", [LATEST], indirect=True)
async def test_latest_coverage_original_examination_rejections(corpus, monkeypatch):
    from research_engine.agents.evidence import resolve_references

    c, run, task, calls, *_ = corpus
    async with c.engine.db.transaction() as session:
        events = list(
            await session.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.run_id == run.id,
                    AuditEvent.actor == "acquisition_coverage",
                )
                .order_by(AuditEvent.created_at, AuditEvent.id)
            )
        )

    def read(reference):
        return json.loads(
            c.engine.artifacts.read(c.project_id, reference["location"], reference["content_hash"])
        )

    async def no_prior(controller):
        return {}

    monkeypatch.setattr(answers, "_previous_coverage", no_prior)
    rows, _ = await answers._records(c)
    verified = {
        e["id"]: e
        for r in rows
        for e in r["evidence"]
        if e["status"] == "verified"
        and e["stance"] == "supporting"
        and not e.get("policy_scope_hold")
    }
    # Use each saved selection and its corresponding raw response, before any
    # semantic repair. Receipts, evidence IDs and permissions are not regenerated.
    prepared, responses = {}, {}
    requirements = dict(c.requirements)
    replayed = 0
    pc = ProjectResearchConfig.model_validate(c.inputs["project_config"])
    for event in events:
        d = event.details
        if event.event == "operation_request_prepared":
            prepared[d["execution_id"]] = d["request_artifact"]
        elif event.event == "provider_response_received":
            responses[d["execution_id"]] = d["response_artifact"]
        elif event.event == "agent_attempt_failed" and d["failure"]["message"].startswith(
            "Retained-original examination"
        ):
            wire, raw = read(prepared[d["execution_id"]]), read(responses[d["execution_id"]])
            context, bindings = wire["context"], wire["reference_bindings"]
            key = context["requirement_id"]
            assert not context["originals"] and raw["disconfirmation_examined"]
            eligible = {
                i: verified[i]
                for item in context["support"]
                for e in item["evidence"]
                if (i := bindings[e["id"]]) in verified
            }
            c.requirements = {key: requirements[key]}
            monkeypatch.setattr(
                answers,
                "_selection",
                lambda *args, ctx=context, links=eligible: (
                    ctx,
                    {"manifest_key": "saved-selection"},
                    links,
                ),
            )

            async def replay(operation, role, schema, ctx, *, validate, raw=raw, bindings=bindings):
                result = schema.model_validate(raw)
                assert not resolve_references(result, bindings)
                validate(result)
                return result

            monkeypatch.setattr(c, "model", replay)
            value = await answers.assess_questions(c, pc)
            item = value["requirements"][0]
            assert item["disconfirmation_examined"] is False
            assert item["provisional_answer"] == raw["provisional_answer"]
            assert item["supporting_evidence_ids"] == [
                bindings[i] for i in raw["supporting_evidence_ids"]
            ]
            replayed += 1
    assert replayed == 10 and not calls
