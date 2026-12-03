from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionConfig, SourcePermission
from research_engine.agents.acquisition import SourceExtraction
from research_engine.config import Settings, load_configuration
from research_engine.db.models import (
    Claim,
    Evidence,
    ResearchProject,
    ResearchRun,
    Source,
    SourcePassage,
)
from research_engine.providers.openai import StructuredProvider
from research_engine.services.acquisition_offline import (
    OfflineRecording,
    offline_configuration,
    validate_offline,
)
from research_engine.services.acquisition_recovery import recover_acquisition
from research_engine.services.acquisition_store import persist_batch, save_document, segments
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever
from research_engine.services.search import TavilySearchClient, request_key, request_parameters
from research_engine.services.tasks import TaskRepository
from research_engine.workers.diagnostics import WorkerFailure
from research_engine.workers.evidence_writer import GPTResearcherWriter
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine


def test_segmentation_preserves_every_character_beyond_legacy_limits():
    text = ("Long original material.\n" * 7000) + "Final material finding with 42 units."
    parts = segments(text, 2400)
    assert "".join(p[2] for p in parts) == text and parts[-1][2].endswith("42 units.")
    assert all(a[1] == b[0] for a, b in zip(parts, parts[1:], strict=False))


def test_query_deduplication_keeps_parameter_and_language_scope():
    from research_engine.agents.acquisition import SearchQuery

    c = AcquisitionConfig()
    q = SearchQuery(
        query="Original   fact",
        requirement_ids=["r"],
        language="hu",
        jurisdiction="X",
        source_type="original",
        intent="original",
    )
    other = q.model_copy(update={"query": "  ORIGINAL fact "})
    assert request_key(request_parameters(q, c)) == request_key(request_parameters(other, c))
    other.language = "ro"
    assert request_key(request_parameters(q, c)) != request_key(request_parameters(other, c))
    q.preferred_domains = ["official.example.org"]
    assert request_parameters(q, c)["include_domains_mode"] == "prefer"
    q.restricted_domains = ["official.example.org"]
    assert request_parameters(q, c)["include_domains_mode"] == "restrict"


async def test_full_offline_investigation_uses_actual_sdk_and_standalone_writer(
    database, settings, tmp_path
):
    report = await validate_offline(settings, tmp_path / "offline")
    assert report["status"] == "completed" and report["external_provider_requests"] == 0
    assert report["search_dispatches"] == 3 and report["extraction_batches"] > 1
    assert report["verified_evidence"] == 2 and report["writer_subprocess_calls"] == 1
    assert report["curation_calls"] == 0 and report["network_guard_blocked_attempts"] == 0
    data = json.loads((tmp_path / "offline/offline-investigation.json").read_text())["snapshot"]
    assert data["claims"][0]["provenance"]["denominator"] == "one day"
    assert all(e["passage_id"] for e in data["evidence"])
    model_ops = [
        e
        for e in data["execution_history"]
        if e["agent"]
        in [
            "acquisition_planner",
            "acquisition_extractor",
            "acquisition_coverage",
            "verifier",
            "acquisition_writer",
        ]
    ]
    assert all(e["provenance"].get("usage_receipts") for e in model_ops)
    assert all(
        r.get("finish_reason") == "stop"
        for e in model_ops
        for r in e["provenance"]["usage_receipts"]
    )
    assert data["financial_summary"]["estimated_search_expenditure"] == "0.048"
    # Exact one-time ledger components from transport receipts, not reservations.
    token = sum(
        Decimal(str(e["provenance"].get("estimated_cost", 0))) for e in data["execution_history"]
    )
    assert Decimal(data["financial_summary"]["token_estimated_expenditure"]) == token
    assert Decimal(data["financial_summary"]["total_exposure"]) == (
        token + Decimal("0.048")
    ).quantize(Decimal("0.000001"))
    for e in model_ops:
        if e["agent"] == "acquisition_writer":
            continue
        setting = e["provenance"]["effective_settings"]
        assert setting["reasoning_effort"] == (
            "low" if e["agent"] in ["acquisition_planner", "acquisition_extractor"] else "medium"
        )


async def seed_native(database, project, settings, fail_schema=None):
    config = offline_configuration()
    async with database.transaction() as session:
        current = await session.get(ResearchProject, project.id)
        current.settings = {
            "research_config": {
                "planning": {"enabled": False, "objectives_as_tasks": True, "wave_planning": False}
            }
        }
        task, _ = await TaskRepository(session, project.id).add(
            "Recorded standard investigation",
            estimated_cost=Decimal("4"),
            completion_criteria="Establish the recorded original operating limit",
        )
        task.provenance = {
            "evidence_requirements": ["Establish the operating limit from independent originals"]
        }
    rec = OfflineRecording(
        json.loads(
            await asyncio.to_thread(Path("examples/offline-acquisition/recording.json").read_text)
        )
    )
    rec.fail_schema = fail_schema
    engine = Engine(
        database,
        settings,
        config,
        SyntheticWorker(),
        StructuredProvider(config, transport=httpx.MockTransport(rec.model_response)),
    )
    engine.search_client = TavilySearchClient(
        "ARE_OFFLINE_SEARCH_KEY", transport=httpx.MockTransport(rec.search_response)
    )
    engine.acquisition_retriever = SafeRetriever(
        transport=httpx.MockTransport(rec.document_response), resolver=rec.resolve
    )
    engine.evidence_writer = rec.writer(config)
    run = await engine.create_run(project.id, mode="live")
    return engine, rec, run, task


async def test_verification_failure_recovers_without_repeated_acquisition_or_extraction(
    database, project, settings
):
    with patch.dict(
        "os.environ",
        {
            "ARE_OFFLINE_MODEL_KEY": "unused-recorded-key",
            "ARE_OFFLINE_SEARCH_KEY": "unused-recorded-search",
        },
    ):
        engine, rec, run, task = await seed_native(
            database, project, settings, "PassageVerification"
        )
        await engine.invoke(run.id)
        before = await project_snapshot(database, project.id)
        t = next(t for t in before["tasks"] if t["id"] == str(task.id))
        assert t["status"] == "blocked" and not t["provenance"]["acquisition_coverage"]["complete"]
        searches = len(rec.searches)
        fetches = len(rec.fetches)
        extracts = sum(m["schema"] == "SourceExtraction" for m in rec.model_calls)
        assert searches == 2 and fetches == 1 and extracts > 1
        assert not [e for e in before["execution_history"] if e["agent"] == "director"]
        preview = await recover_acquisition(engine, run.id, task.id)
        assert not preview["applied"] and preview["paid_calls"] == 0
        with pytest.raises(ValueError, match="--allow-paid"):
            await recover_acquisition(engine, run.id, task.id, apply=True)
        calls_before = len(rec.model_calls) + len(rec.searches) + rec.writer_calls
        rec.fail_schema = None
        result = await recover_acquisition(engine, run.id, task.id, apply=True, allow_paid=True)
        assert result["status"] == "completed" and not result["research_wave_added"]
        assert (
            result["paid_calls"]
            == len(rec.model_calls) + len(rec.searches) + rec.writer_calls - calls_before
        )
        assert len(rec.searches) == 3 and len(rec.fetches) == 2
        # Only newly acquired beta source has a new extraction; old alpha batches are reused.
        assert sum(m["schema"] == "SourceExtraction" for m in rec.model_calls) == extracts + 1
        after = await project_snapshot(database, project.id)
        assert after["runs"][0]["wave"] == before["runs"][0]["wave"] == 1
        assert after["tasks"][0]["attempt_count"] == before["tasks"][0]["attempt_count"] == 1
        original_usage = {u["id"]: u for u in before["usage"]}
        assert all(
            next(u for u in after["usage"] if u["id"] == k) == v for k, v in original_usage.items()
        )
        charged = [
            key for u in after["usage"] for key in u["details"].get("charged_operation_keys", [])
        ]
        assert len(charged) == len(set(charged))
        assert all(Decimal(b["reserved"]) == 0 for b in after["budgets"])
        assert len(after["claims"]) == 1 and len(after["evidence"]) == 2


async def test_full_copy_flag_does_not_establish_retention_permission(
    database, project, settings, config
):
    config.research.preserve_sources = True
    engine = Engine(database, settings, config, SyntheticWorker(), None)
    receipt = await save_document(
        engine,
        project.id,
        "https://unlicensed.example.org/source",
        "Unlicensed",
        b"An original fact.",
        AcquisitionConfig(),
    )
    async with database.transaction() as s:
        passages = list(
            await s.scalars(
                select(SourcePassage).where(
                    SourcePassage.acquisition_document_id == uuid.UUID(receipt.document_id)
                )
            )
        )
    assert not passages  # Unknown processing permission means no original parsing.
    assert any("not parsed" in reason for reason in receipt.limitations)
    assert any("permission" in reason.lower() for reason in receipt.limitations)


async def test_permission_limited_passages_preserve_version_and_explicit_gaps(
    database, project, settings, config
):
    engine = Engine(database, settings, config, SyntheticWorker(), None)
    acquisition = AcquisitionConfig(
        passage_chars=200,
        batch_chars=1000,
        permissions=[
            SourcePermission(
                domain="licensed.example.org",
                passages=True,
                max_passage_chars=250,
                permission_basis="Fixture quotation permission",
            )
        ],
    )
    receipt = await save_document(
        engine,
        project.id,
        "https://licensed.example.org/source",
        "Licensed",
        b"A" * 1000,
        acquisition,
    )
    async with database.transaction() as s:
        passages = list(
            await s.scalars(
                select(SourcePassage).where(
                    SourcePassage.acquisition_document_id == uuid.UUID(receipt.document_id)
                )
            )
        )
    assert sum(len(p.text or "") for p in passages) <= 250
    assert len(passages) == 5 and sum(p.text is None for p in passages) == 4
    assert any("withheld" in reason for reason in receipt.limitations)


async def test_unknown_registry_references_and_omitted_passages_are_rejected(
    database, project, settings, config
):
    engine = Engine(database, settings, config, SyntheticWorker(), None)
    receipt = await save_document(
        engine,
        project.id,
        "https://documents.invalid/fixture",
        "Unverified import",
        b"Original quotation",
        AcquisitionConfig(),
        origin="imported",
    )
    async with database.transaction() as s:
        p = await s.get(SourcePassage, uuid.UUID(receipt.passage_ids[0]))
    payload = {
        "claims": [
            {
                "text": "Claim",
                "kind": "direct",
                "requirement_ids": ["r"],
                "jurisdiction": None,
                "time_period": None,
                "units": None,
                "denominator": None,
                "references": [
                    {
                        "source_id": str(uuid.uuid4()),
                        "document_id": receipt.document_id,
                        "passage_id": str(p.id),
                        "excerpt": "Original quotation",
                        "stance": "supporting",
                    }
                ],
            }
        ],
        "processed_passage_ids": [str(p.id)],
        "passage_assessments": [
            {"passage_id": str(p.id), "languages": ["en"], "material": True, "rationale": "fixture"}
        ],
        "unresolved_questions": [],
    }
    run = await engine.create_run(project.id, mode="synthetic")
    async with database.transaction() as s:
        task, _ = await TaskRepository(s, project.id).add("Validate source contract")
    with pytest.raises(ValueError, match="Unknown source"):
        await persist_batch(
            engine,
            project.id,
            run.id,
            task.id,
            SourceExtraction.model_validate(payload),
            {str(p.id): p},
            {"r"},
        )
    payload["processed_passage_ids"] = []
    with pytest.raises(ValueError, match="omitted or invented"):
        await persist_batch(
            engine,
            project.id,
            run.id,
            task.id,
            SourceExtraction.model_validate(payload),
            {str(p.id): p},
            {"r"},
        )
    async with database.transaction() as s:
        assert not list(await s.scalars(select(Claim).where(Claim.task_id == task.id)))


async def test_writer_actual_subprocess_never_acquires_or_curates(tmp_path):
    config = load_configuration(Path("config"), "balanced")
    response = {
        "choices": [
            {
                "message": {"role": "assistant", "content": "Recorded report [E:fixture]"},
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
    result = await GPTResearcherWriter(config, offline_response=response).write(
        {
            "trusted_brief": {
                "question": "Offline writer",
                "writer_instruction": "Use supplied IDs",
            },
            "evidence": [{"id": "fixture"}],
        }
    )
    assert (
        result.usage["model_calls"] == 1
        and result.usage["usage_receipts"][0]["finish_reason"] == "stop"
    )
    assert result.diagnostics["acquisition_calls"] == result.diagnostics["curation_calls"] == 0
    assert result.diagnostics["recorded_http_dispatches"] == 1


async def test_writer_empty_reasoning_response_is_bounded_and_accounted():
    cfg = load_configuration(Path("config"), "balanced")
    response = {
        "choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 8000,
            "total_tokens": 8100,
            "completion_tokens_details": {"reasoning_tokens": 8000},
        },
    }
    with pytest.raises(WorkerFailure) as failure:
        await GPTResearcherWriter(cfg, offline_response=response).write(
            {
                "trusted_brief": {
                    "question": "Bounded writer failure",
                    "writer_instruction": "Use supplied evidence",
                },
                "evidence": [],
            }
        )
    assert failure.value.partial_result.diagnostics["recorded_http_dispatches"] == 1
    assert failure.value.usage_metadata["usage_complete"] is True
    usage = failure.value.partial_result.usage
    assert usage["model_calls"] == 1 and len(usage["usage_receipts"]) == 1
    assert usage["usage_receipts"][0]["finish_reason"] == "length"
    assert usage["output_tokens"] == usage["reasoning_tokens"] == 8000
    assert usage["estimated_cost"] > 0


async def test_acquisition_caches_only_compatible_search_requests(database, project, settings):
    from research_engine.agents.acquisition import SearchQuery
    from research_engine.services.acquisition import EvidenceAcquisition

    with patch.dict(
        "os.environ",
        {"ARE_OFFLINE_MODEL_KEY": "offline-key", "ARE_OFFLINE_SEARCH_KEY": "offline-search"},
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        async with database.transaction() as session:
            second, _ = await TaskRepository(session, project.id).add(
                "A distinct investigation with compatible search", estimated_cost=Decimal("4")
            )
        query = SearchQuery.model_validate(rec.query(rec.data["queries"][0]))
        one = EvidenceAcquisition(engine, project.id, run.id, task.id)
        one.requirements = {"req-1": "r", "completion": "c"}
        await one.search(query)
        two = EvidenceAcquisition(engine, project.id, run.id, second.id)
        two.requirements = one.requirements
        result = await two.search(query)
        assert result.cached_from_execution and len(rec.searches) == 1
        query = query.model_copy(update={"restricted_domains": ["alpha.example.org"]})
        await two.search(query)
        assert len(rec.searches) == 2


async def test_incomplete_coverage_never_completes_on_source_counts(database, project, settings):
    with patch.dict(
        "os.environ",
        {"ARE_OFFLINE_MODEL_KEY": "offline-key", "ARE_OFFLINE_SEARCH_KEY": "offline-search"},
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        engine.config.acquisition.max_rounds = 1
        # Derive/run with the same frozen setting, never mutate an already running investigation.
        async with database.transaction() as session:
            row = await session.get(ResearchRun, run.id)
            row.settings = engine.config.model_dump(mode="json")
            row.config_hash = engine.config.fingerprint()
        await engine.invoke(run.id)
        data = await project_snapshot(database, project.id)
        taskrow = next(t for t in data["tasks"] if t["id"] == str(task.id))
        assert taskrow["status"] == "blocked"
        assert not taskrow["provenance"]["acquisition_coverage"]["complete"]
        assert any(
            "independent" in g for g in taskrow["provenance"]["acquisition_coverage"]["gaps"]
        )
        assert len([e for e in data["evidence"] if e["verification_status"] == "verified"]) == 1
        assert not [e for e in data["execution_history"] if e["agent"] in ["critic", "analyst"]]


async def test_source_count_limit_and_call_limit_preserve_unprocessed_material(
    database, project, settings
):
    with patch.dict(
        "os.environ",
        {"ARE_OFFLINE_MODEL_KEY": "offline-key", "ARE_OFFLINE_SEARCH_KEY": "offline-search"},
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        engine.config.acquisition.max_model_calls = 2
        async with database.transaction() as session:
            row = await session.get(ResearchRun, run.id)
            row.settings = engine.config.model_dump(mode="json")
            row.config_hash = engine.config.fingerprint()
        await engine.invoke(run.id)
        data = await project_snapshot(database, project.id)
        t = next(t for t in data["tasks"] if t["id"] == str(task.id))
        assert (
            t["status"] == "blocked"
            and t["provenance"]["acquisition_coverage"]["unprocessed_passages"] > 0
        )
        assert len(rec.model_calls) <= 2
        assert all(Decimal(b["reserved"]) == 0 for b in data["budgets"])
        assert data["source_passages"] and data["acquisition_documents"]


async def test_live_acceptance_cannot_run_without_separate_approval():
    from research_engine.services.acquisition_acceptance import run_acceptance

    with pytest.raises(ValueError, match="--allow-paid"):
        await run_acceptance(Settings(), {}, allow_paid=False)


def test_writer_registry_rejects_unknown_and_mistyped_references():
    from research_engine.services.acquisition import validate_narrative_references

    sid, eid, pid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    source = Source(id=sid, canonical_url="https://official.example.org/original")
    evidence = Evidence(id=eid, source_id=sid, passage_id=pid)
    validate_narrative_references(f"A recorded fact [E:{eid}] [P:{pid}]", [evidence], {sid: source})
    for report in [
        f"Wrong reference type [E:{pid}]",
        f"Unknown [P:{uuid.uuid4()}]",
        f"Unretrieved original [E:{eid}] https://unavailable.example.org/",
    ]:
        with pytest.raises(ValueError):
            validate_narrative_references(report, [evidence], {sid: source})


async def test_cumulative_investigation_deadline_blocks_dispatch_without_unknown_cost(
    database, project, settings
):
    from research_engine.db.models import AgentExecution

    with patch.dict(
        "os.environ",
        {"ARE_OFFLINE_MODEL_KEY": "offline-key", "ARE_OFFLINE_SEARCH_KEY": "offline-search"},
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        async with database.transaction() as session:
            session.add(
                AgentExecution(
                    project_id=project.id,
                    run_id=run.id,
                    task_id=task.id,
                    operation_key=f"{task.id}:prior-local-duration",
                    agent="acquisition_fetch",
                    status="completed",
                    provider="local_retrieval",
                    duration_seconds=engine.config.research.timeout + 1,
                    provenance={"actual_cost": 0, "usage_complete": True},
                )
            )
        await engine.invoke(run.id)
        assert not rec.model_calls and not rec.searches and not rec.fetches
        data = await project_snapshot(database, project.id)
        saved = next(t for t in data["tasks"] if t["id"] == str(task.id))
        assert saved["status"] == "blocked"
        assert (
            saved["provenance"]["acquisition_coverage"]["failure_type"] == "ExecutionDeadlineError"
        )
        assert data["financial_summary"]["unreconciled_exposure"] in {"0", "0.0"}
        assert all(Decimal(b["reserved"]) == 0 for b in data["budgets"])


async def test_imported_empirical_claim_cannot_become_independent_evidence(
    database, project, settings
):
    from research_engine.db.models import SourcePassage
    from research_engine.services.acquisition import EvidenceAcquisition

    with patch.dict(
        "os.environ",
        {"ARE_OFFLINE_MODEL_KEY": "offline-key", "ARE_OFFLINE_SEARCH_KEY": "offline-search"},
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        raw = b"An imported empirical assertion requires independent original corroboration."
        from research_engine.services.acquisition_store import digest

        receipt = await save_document(
            engine,
            project.id,
            "https://documents.invalid/" + digest(raw),
            "Imported background",
            raw,
            engine.config.acquisition,
            origin="imported",
        )
        async with database.transaction() as session:
            passage = await session.get(SourcePassage, uuid.UUID(receipt.passage_ids[0]))
        payload = {
            "claims": [
                {
                    "text": raw.decode(),
                    "kind": "direct",
                    "requirement_ids": ["r"],
                    "jurisdiction": None,
                    "time_period": None,
                    "units": None,
                    "denominator": None,
                    "references": [
                        {
                            "source_id": receipt.source_id,
                            "document_id": receipt.document_id,
                            "passage_id": str(passage.id),
                            "excerpt": raw.decode(),
                            "stance": "supporting",
                        }
                    ],
                }
            ],
            "processed_passage_ids": [str(passage.id)],
            "passage_assessments": [
                {
                    "passage_id": str(passage.id),
                    "languages": ["en"],
                    "material": True,
                    "rationale": "Imported factual assertion",
                }
            ],
            "unresolved_questions": [],
        }
        await persist_batch(
            engine,
            project.id,
            run.id,
            task.id,
            SourceExtraction.model_validate(payload),
            {str(passage.id): passage},
            {"r"},
        )
        await EvidenceAcquisition(engine, project.id, run.id, task.id).verify()
        data = await project_snapshot(database, project.id)
        assert data["evidence"][0]["verification_status"] == "unsupported"
        assert data["claims"][0]["status"] == "unsupported"
        assert "imported" in data["evidence"][0]["provenance"]["verification"]["rationale"]
        assert not rec.model_calls


async def test_synthetic_mode_never_dispatches_acquisition_search(database, project, settings):
    from research_engine.workers.synthetic import SyntheticAgents

    config = offline_configuration()
    config.workflow.require_human_review = False
    config.limits.max_waves = 1
    async with database.transaction() as session:
        current = await session.get(ResearchProject, project.id)
        current.settings = {
            "research_config": {
                "planning": {"enabled": False, "objectives_as_tasks": True, "wave_planning": False}
            }
        }
        await TaskRepository(session, project.id).add(
            "Synthetic configuration validation", estimated_cost=Decimal("1")
        )
    engine = Engine(database, settings, config, SyntheticWorker(), SyntheticAgents())

    class NoSearch:
        async def search(self, *args, **kwargs):
            raise AssertionError("Synthetic mode must never dispatch Tavily")

    engine.search_client = NoSearch()
    run = await engine.create_run(project.id, mode="synthetic")
    await engine.invoke(run.id)
    data = await project_snapshot(database, project.id)
    assert not any(e["agent"].startswith("acquisition_") for e in data["execution_history"])
    assert any(t["status"] == "completed" for t in data["tasks"])


async def test_invalid_source_response_is_retryable_without_repeating_valid_stages(
    database, project, settings
):
    with patch.dict(
        "os.environ",
        {"ARE_OFFLINE_MODEL_KEY": "offline-key", "ARE_OFFLINE_SEARCH_KEY": "offline-search"},
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        rejected = {"done": False}

        def response(request):
            result = rec.model_response(request)
            body = json.loads(request.content)
            if body["response_format"]["json_schema"]["name"] == "SourceExtraction":
                payload = result.json()
                value = json.loads(payload["choices"][0]["message"]["content"])
                if value["claims"] and not rejected["done"]:
                    rejected["done"] = True
                    value["claims"][0]["references"][0]["source_id"] = str(uuid.uuid4())
                    payload["choices"][0]["message"]["content"] = json.dumps(value)
                    return httpx.Response(200, json=payload, request=request)
            return result

        engine.agents.transport = httpx.MockTransport(response)
        await engine.invoke(run.id)
        before = await project_snapshot(database, project.id)
        failed = next(e for e in before["execution_history"] if e["status"] == "failed")
        assert failed["agent"] == "acquisition_extractor" and failed["provenance"]["usage_complete"]
        assert any(a["kind"] == "acquisition_rejected_output" for a in before["artifacts"])
        assert len(rec.searches) == 2 and len(rec.fetches) == 1
        await recover_acquisition(engine, run.id, task.id, apply=True, allow_paid=True)
        after = await project_snapshot(database, project.id)
        assert next(t for t in after["tasks"] if t["id"] == str(task.id))["status"] == "completed"
        retried = next(e for e in after["execution_history"] if e["id"] == failed["id"])
        assert retried["retry_count"] == 1 and retried["status"] == "completed"
        assert sum(m["schema"] == "SearchPlan" for m in rec.model_calls) == 1
        assert len(rec.searches) == 3 and len(rec.fetches) == 2
        charged = [
            k for u in after["usage"] for k in u["details"].get("charged_operation_keys", [])
        ]
        assert len(charged) == len(set(charged))
        assert all(Decimal(b["reserved"]) == 0 for b in after["budgets"])
    expected = Decimal("0")
    for call in rec.model_calls:
        profile = next(p for p in engine.config.models.values() if p.model == call["body"]["model"])
        expected += (
            Decimal("100") * Decimal(str(profile.input_per_million))
            + Decimal("40") * Decimal(str(profile.output_per_million))
        ) / Decimal("1000000")
    writer = engine.config.models[engine.config.acquisition.writer_profile]
    expected += (
        Decimal("100") * Decimal(str(writer.input_per_million))
        + Decimal("40") * Decimal(str(writer.output_per_million))
    ) / Decimal("1000000")
    assert Decimal(after["financial_summary"]["token_estimated_expenditure"]) == expected
