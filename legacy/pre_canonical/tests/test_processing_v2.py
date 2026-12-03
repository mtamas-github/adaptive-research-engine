from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select
from test_acquisition import seed_native

from research_engine.agents.acquisition import SearchPlan
from research_engine.config import Configuration
from research_engine.db.models import AgentExecution, ResearchRun, ResearchTask
from research_engine.providers.diagnostics import OperationValidationError, SemanticValidationError
from research_engine.services.acquisition_v2 import EvidenceAcquisitionV2
from research_engine.services.processing_revision import (
    compatible_processing,
    proposed_processing,
    revise_processing,
)


def test_legacy_fingerprint_and_narrow_compatibility():
    original = Configuration()
    assert (
        original.fingerprint()
        == hashlib.sha256(
            original.model_dump_json(
                exclude={
                    "acquisition": {
                        "processing_version",
                        "semantic_correction_attempts",
                        "downstream_reserve_usd",
                        "question_driven",
                    }
                }
            ).encode()
        ).hexdigest()
    )
    from research_engine.config import load_configuration

    original = load_configuration(Path("config"), "comprehensive")
    updated = proposed_processing(original, output_tokens=8192)
    assert compatible_processing(original, updated)
    assert updated.models[updated.agents["acquisition_extractor"]].max_output_tokens == 8192
    assert (
        updated.models[updated.agents["acquisition_planner"]].max_output_tokens
        == original.models[original.agents["acquisition_planner"]].max_output_tokens
    )
    updated.research.source = "local"
    assert not compatible_processing(original, updated)
    updated = proposed_processing(original)
    updated.limits.max_cost += 1
    assert not compatible_processing(original, updated)


async def test_semantic_corrections_are_bounded_persistent_and_cached(database, project, settings):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await seed_native(database, project, settings)
        async with database.transaction() as session:
            current_run = await session.get(ResearchRun, run.id)
            current_run.status = "review"
            current_task = await session.get(ResearchTask, task.id)
            current_task.provenance = {**current_task.provenance, "run_id": str(run.id)}
            current_task.status = "blocked"
        await revise_processing(database, run.id, task.id, apply=True, output_tokens=8192)
        # Rebuild native provider with the approved new configuration.
        from research_engine.providers.openai import StructuredProvider

        async with database.transaction() as s:
            current = await s.get(ResearchRun, run.id)
            engine.config = Configuration.model_validate(current.settings)
        import httpx

        engine.agents = StructuredProvider(
            engine.config, transport=httpx.MockTransport(rec.model_response)
        )
        controller = EvidenceAcquisitionV2(engine, project.id, run.id, task.id)
        controller.requirements = {"req-1": "Fixture", "completion": "Fixture"}
        calls = {"n": 0}

        def validate(value):
            calls["n"] += 1
            if calls["n"] == 1:
                raise SemanticValidationError(
                    "Precise reference problem", "claims[0].passage_id", "bad", ["allowed"]
                )

        await controller.model(
            "bounded-unit", "acquisition_planner", SearchPlan, {}, validate=validate
        )
        assert len(rec.model_calls) == 2
        await controller.model(
            "bounded-unit", "acquisition_planner", SearchPlan, {}, validate=validate
        )
        assert len(rec.model_calls) == 2

        def invalid(value):
            raise SemanticValidationError(
                "Unrecoverable output item", "claims[0].passage_id", "bad", ["allowed"]
            )

        with pytest.raises(OperationValidationError):
            await controller.model(
                "exhaust-unit", "acquisition_planner", SearchPlan, {}, validate=invalid
            )
        assert len(rec.model_calls) == 5
        with pytest.raises(OperationValidationError):
            await controller.model(
                "exhaust-unit", "acquisition_planner", SearchPlan, {}, validate=invalid
            )
        assert len(rec.model_calls) == 5
        async with database.transaction() as s:
            operations = list(
                await s.scalars(select(AgentExecution).where(AgentExecution.run_id == run.id))
            )
        assert len([o for o in operations if o.status == "failed"]) == 4
        assert all(o.output.get("rejected") for o in operations if o.status == "failed")


async def test_writer_cancellation_preserves_real_subprocess_checkpoint(tmp_path):
    import asyncio
    import sys

    from research_engine.config import load_configuration
    from research_engine.workers.diagnostics import WorkerFailure
    from research_engine.workers.evidence_writer import GPTResearcherWriter

    config = load_configuration(Path("config"), "comprehensive")
    writer = GPTResearcherWriter(
        config, offline_response={"fixture": True}, checkpoint_dir=tmp_path / "durable"
    )
    original = asyncio.create_subprocess_exec
    children = []
    script = """import json,sys,time
from pathlib import Path
sys.addaudithook(lambda event,args: (_ for _ in ()).throw(RuntimeError('offline')) if event.startswith('socket.') else None)
Path(sys.argv[1]).write_text(json.dumps({'report':'CANCELLATION FIXTURE ONLY','status':'partial','usage':{'model_calls':1,'usage_complete':True,'usage_receipts':[{'provider':'openai','model':'fixture','usage_available':True,'estimated_cost':0.00003,'input_tokens':100,'output_tokens':40}]}}))
time.sleep(30)
"""

    async def spawn(*args, **kwargs):
        process = await original(sys.executable, "-c", script, args[-1], **kwargs)
        children.append(process)
        return process

    with patch("asyncio.create_subprocess_exec", spawn):
        task = asyncio.create_task(
            writer.write(
                {"trusted_brief": {"question": "Offline cancellation fixture"}, "evidence": []}
            )
        )
        for _ in range(200):
            if list((tmp_path / "durable").glob("*.json")):
                break
            await asyncio.sleep(0.01)
        assert list((tmp_path / "durable").glob("*.json"))
        task.cancel()
        with pytest.raises(WorkerFailure) as failure:
            await task
    assert failure.value.usage_metadata["usage_complete"] is True
    assert await asyncio.to_thread(
        Path(failure.value.partial_result.diagnostics["checkpoint_location"]).exists
    )
    assert children[0].returncode is not None
