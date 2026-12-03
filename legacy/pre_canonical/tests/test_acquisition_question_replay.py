from __future__ import annotations

import asyncio
import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from test_acquisition import seed_native

from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.config import Settings
from research_engine.db.models import ResearchRun, ResearchTask
from research_engine.providers.openai import StructuredProvider
from research_engine.services.acquisition_question_replay import (
    QuestionReplayTransport,
    validate_question_corpus,
)
from research_engine.services.reporting import project_snapshot
from research_engine.services.retrieval import SafeRetriever
from research_engine.services.search import TavilySearchClient
from research_engine.services.tasks import canonical_key


def actual_snapshot():
    path = Path(
        os.getenv("ARE_QUESTION_CORPUS_SNAPSHOT", "/tmp/are-orchestration-before-state.json")
    )
    if not path.exists():
        pytest.skip("Latest genuine corpus snapshot not available for isolated replay")
    return path


def reviewed_gap_leads():
    path = Path("docs/recovery/question-orchestration-7b3a56db/approved-gap-leads.json")
    leads = json.loads(path.read_text())
    assert len(leads) == 6
    for lead in leads:
        assert lead["provisional"] and not lead["policy_waivers_allowed"]
        assert (
            hashlib.sha256(Path(lead["source_path"]).read_bytes()).hexdigest()
            == lead["source_sha256"]
        )
    return [*leads, dict(leads[0])]


@pytest.mark.integration
async def test_existing_actual_corpus_question_driven_recovery_keeps_verified_history(
    database, tmp_path
):
    report = await validate_question_corpus(
        Settings(),
        database.engine.url.render_as_string(hide_password=False),
        actual_snapshot(),
        tmp_path / "question-replay",
        gap_leads=reviewed_gap_leads(),
    )
    assert report["retained_verified_evidence"] >= 93
    assert report["historical_claim_classifications_preserved"] >= 504
    assert report["available_passages"] == 583 and report["withheld_passages"] == 597
    assert report["permission_held_passages"] == 95
    assert report["initial_schemas"] == ["QuestionAssessment"] * 4
    assert len(report["configured_gap_lead_keys"]) == 6
    assert report["configured_gap_lead_rows"] == 7
    assert report["question_context_max_chars"] <= 25000
    present = report["coverage"]["provisional_gap_leads"]
    assert all(
        sum(g["key"] == key for g in present) == 1 for key in report["configured_gap_lead_keys"]
    )
    assert report["search_dispatches_simulated"] >= 1 and report["searches_unique"]
    assert report["model_schemas"].get("FactualReview", 0) == 0
    assert report["model_schemas"].get("ExtractionChoices", 0) >= 1
    assert report["model_schemas"].get("VerificationChoices", 0) >= 1
    assert report["new_simulated_claims"] >= 1
    assert report["original_verification_attempts"] == []
    assert (
        report["external_provider_requests"] == 0
        and report["external_network_attempts_blocked"] == []
    )
    assert report["historical_financial_records_preserved"]
    assert report["wave_preserved"] == 1 and report["attempt_count_preserved"] == 1
    assert report["recovered_cache_no_repeated_provider_calls"]
    assert len(report["coverage"]["requirements"]) == 4
    assert report["coverage"]["complete"] is False and report["report_characters"] > 10000
    assert report["coverage"]["technical_failure"] is False
    assert Decimal(report["run_financial"]["limit"]) == 5
    assert Decimal(report["run_financial"]["spent"]) <= 5
    for stage, usage in report["stage_resources"]["stages"].items():
        limit = report["stage_limits"]["stages"][stage]
        assert usage["model_calls"] <= limit["max_model_calls"]
        assert usage["search_calls"] <= limit["max_search_calls"]
        assert Decimal(str(usage["cost"])) <= Decimal(limit["max_cost_usd"])
        assert not usage["unreconciled_dispatches"]


@pytest.mark.integration
async def test_same_native_question_flow_handles_unrelated_technical_topic(
    database, project, settings, tmp_path
):
    question = "Which voltage and temperature limits are supported for a laboratory battery charger by manufacturer manuals and test logs?"
    with patch.dict(
        os.environ,
        {"ARE_OFFLINE_MODEL_KEY": "offline-only", "ARE_OFFLINE_SEARCH_KEY": "offline-search-only"},
    ):
        engine, _, run, task = await seed_native(database, project, settings)
        engine.config.acquisition.processing_version = 2
        engine.config.acquisition.question_driven = ResearchStagePolicy(enabled=True)
        engine.config.research.source = "web"
        recording = QuestionReplayTransport()
        engine.agents = StructuredProvider(
            engine.config, transport=httpx.MockTransport(recording.model_response)
        )
        engine.search_client = TavilySearchClient(
            engine.config.search.api_key_env,
            transport=httpx.MockTransport(recording.search_response),
        )
        engine.acquisition_retriever = SafeRetriever(
            transport=httpx.MockTransport(recording.document_response), resolver=recording.resolve
        )
        async with database.transaction() as session:
            current = await session.get(ResearchRun, run.id)
            current.settings = engine.config.model_dump(mode="json")
            current.config_hash = engine.config.fingerprint()
            current_task = await session.get(ResearchTask, task.id)
            current_task.text = question
            current_task.canonical_key = canonical_key(question)
            current_task.completion_criteria = f"Answer the original question: {question} Provide a matrix of voltage, temperature, test conditions and uncertainty."
            current_task.provenance = {
                **current_task.provenance,
                "evidence_requirements": [
                    "For the laboratory battery charger, identify supported voltage and temperature limits from original manufacturer manuals and test logs, with test conditions and uncertainty.",
                ],
            }
        await engine.invoke(run.id)
        final = await project_snapshot(database, project.id)
    found = next(t for t in final["tasks"] if t["id"] == str(task.id))
    assert recording.model_calls[0]["schema"] == "QuestionAssessment"
    assert recording.search_calls and len({q["query"] for q in recording.search_calls}) == len(
        recording.search_calls
    )
    assert recording.new_passages and not recording.original_verification_attempts
    assert not [c for c in recording.model_calls if c["schema"] == "FactualReview"]
    assert len(found["provenance"]["acquisition_coverage"]["requirements"]) == 2
    assert "agricultur" not in json.dumps(
        [c["context"] for c in recording.model_calls], ensure_ascii=False
    ).casefold().replace("not agricultural findings", "")
    assert not [o for o in final["execution_history"] if o["agent"] == "analyst"]
    assert question in json.dumps([c["context"] for c in recording.model_calls], ensure_ascii=False)
    outcomes = [a for a in final["artifacts"] if a["kind"] == "acquisition_outcome"]
    saved = json.loads(
        engine.artifacts.read(project.id, outcomes[-1]["location"], outcomes[-1]["content_hash"])
    )
    assert question in saved["report"]
    assert "## req-1" in saved["report"] and "## completion" in saved["report"]
    proof = {
        "validation_kind": "OFFLINE SIMULATION — unrelated laboratory battery charger topic",
        "original_question": question,
        "requirements": len(found["provenance"]["acquisition_coverage"]["requirements"]),
        "model_schemas": [c["schema"] for c in recording.model_calls],
        "model_dispatches_simulated": len(recording.model_calls),
        "search_dispatches_simulated": len(recording.search_calls),
        "original_question_in_report": question in saved["report"],
        "original_question_in_model_context": True,
        "optional_premium_dispatches": 0,
        "external_provider_requests": 0,
        "report_characters": len(saved["report"]),
    }
    await asyncio.to_thread(
        (tmp_path / "unrelated-topic-proof.json").write_text, json.dumps(proof, indent=2)
    )
