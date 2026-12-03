"""Recorded benchmark routing; isolated PostgreSQL, simulated agents, no providers."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select
from test_acquisition_controller import controller as controller

from research_engine.acquisition_config import AcquisitionScope, SourcePermission
from research_engine.agents.acquisition import FetchReceipt, SearchQuery
from research_engine.db.models import AcquisitionDocument, AgentExecution, Source, SourcePassage
from research_engine.project_config import ProjectResearchConfig
from research_engine.services import acquisition
from research_engine.services.acquisition import PROTOCOL, load_question_state
from research_engine.services.acquisition_store import digest

FIXTURES = Path(__file__).parent / "fixtures" / "fresh-benchmark-semantics"


def recorded_queries():
    return [
        SearchQuery.model_validate(
            json.loads((FIXTURES / f"search-{i}-request.json").read_text())["query_plan"]
        )
        for i in range(1, 5)
    ]


@pytest.fixture
async def retained(controller):
    """Copy only original source records/text into the isolated test project.

    Claims, evidence, provider responses and production project IDs are not imported.
    Receipt identity fields are remapped faithfully to those source copies.
    """
    c = controller
    project = yaml.safe_load(
        (Path(__file__).parent / "fixtures/fresh-benchmark-semantics/project.yaml").read_text()
    )
    c.config.scope = AcquisitionScope.model_validate(project["acquisition_scope"])
    c.config.permissions = [
        SourcePermission.model_validate(p) for p in project["acquisition_permissions"]
    ]
    c.engine.config.acquisition = c.config.model_copy(deep=True)
    c.config_hash = c.engine.config.fingerprint()
    c.requirements = {
        "req-1": "Recorded definitions criterion",
        "req-2": "Recorded relationship criterion",
        "completion": "Recorded combined criterion",
    }
    data = json.loads((FIXTURES / "source-documents.json").read_text())
    ids = {
        row["id"]: uuid.uuid4()
        for kind in ("sources", "documents", "passages")
        for row in data[kind]
    }
    async with c.engine.db.transaction() as session:
        for row in data["sources"]:
            session.add(
                Source(
                    **{
                        k: row[k]
                        for k in (
                            "original_url",
                            "canonical_url",
                            "title",
                            "publisher",
                            "jurisdiction",
                            "content_hash",
                            "retrieval_status",
                            "provenance",
                        )
                    },
                    id=ids[row["id"]],
                    project_id=c.project_id,
                )
            )
        await session.flush()
        for row in data["documents"]:
            session.add(
                AcquisitionDocument(
                    **{
                        k: row[k]
                        for k in (
                            "raw_content_hash",
                            "text_hash",
                            "policy_hash",
                            "byte_size",
                            "provenance",
                        )
                    },
                    id=ids[row["id"]],
                    project_id=c.project_id,
                    source_id=ids[row["source_id"]],
                    original_document_id=None,
                )
            )
        await session.flush()
        for row in data["passages"]:
            # Historical processing state belongs to the original task, not this fixture.
            session.add(
                SourcePassage(
                    **{
                        k: row[k]
                        for k in (
                            "content_hash",
                            "text",
                            "locator",
                            "start_offset",
                            "end_offset",
                            "provenance",
                        )
                    },
                    id=ids[row["id"]],
                    project_id=c.project_id,
                    source_id=ids[row["source_id"]],
                    acquisition_document_id=ids[row["acquisition_document_id"]],
                )
            )
        for entry in json.loads((FIXTURES / "retrieval-receipts.json").read_text()):
            if entry["receipt"]["status"] != "retrieved":
                continue
            request = {
                **entry["request"],
                "config_hash": c.config_hash,
                "controller_protocol": PROTOCOL,
            }
            receipt = FetchReceipt.model_validate(
                {
                    **entry["receipt"],
                    "source_id": str(ids[entry["receipt"]["source_id"]]),
                    "document_id": str(ids[entry["receipt"]["document_id"]]),
                    "passage_ids": [str(ids[p]) for p in entry["receipt"]["passage_ids"]],
                }
            )
            hash_, location = c.engine.artifacts.put(c.project_id, json.dumps(request).encode())
            session.add(
                AgentExecution(
                    project_id=c.project_id,
                    run_id=c.run_id,
                    task_id=c.task_id,
                    agent="acquisition_fetch",
                    operation_key=f"{c.task_id}:fetch:{digest(request['url'])}",
                    status="completed",
                    output=receipt.model_dump(mode="json"),
                    provenance={"request_artifact": {"location": location, "content_hash": hash_}},
                )
            )
    await c.restore()
    return c


async def test_all_four_recorded_queries_reuse_proven_retained_originals(retained):
    c = retained
    for q in recorded_queries():
        c.validate_query(q)
        result = await c.retained_query_documents(q)
        assert result is not None
        document_ids, pending_ids = result
        assert len(document_ids) == 1 and len(pending_ids) == 2
        # Both adjacent passages, including the previously dropped continuation,
        # remain available without downloading a second copy of the original.
        c.processed.update(pending_ids)
        assert await c.retained_query_documents(q) == (document_ids, set())
        c.processed.clear()
    assert not c.engine.search_client.calls and not c.engine.acquisition_retriever.calls
    assert not c.queries and not c.search_uses and c.round == 0


async def test_reuse_does_not_hide_new_sources_disconfirmation_or_restricted_paths(retained):
    c = retained
    q = recorded_queries()[0]
    assert await c.retained_query_documents(q.model_copy(update={"intent": "disconfirm"})) is None
    assert (
        await c.retained_query_documents(
            q.model_copy(update={"query": "Find additional sources qualifying " + q.query})
        )
        is None
    )
    assert (
        await c.retained_query_documents(
            q.model_copy(
                update={
                    "query": "Retrieve https://oceanservice.noaa.gov/facts/tides.html and https://oceanservice.noaa.gov/facts/new.html"
                }
            )
        )
        is None
    )
    assert (
        await c.retained_query_documents(
            q.model_copy(
                update={
                    "query": "Retrieve https://oceanservice.noaa.gov/education/tutorial_tides/tides01_intro.html"
                }
            )
        )
        is None
    )
    # A receipt without accessible retained text cannot avoid genuine acquisition.
    async with c.engine.db.transaction() as session:
        for p in await session.scalars(
            select(SourcePassage).where(SourcePassage.project_id == c.project_id)
        ):
            p.text = None
    assert await c.retained_query_documents(q) is None


async def test_controller_routes_actual_queries_to_retained_processing_without_search(
    retained, monkeypatch
):
    c = retained
    # The acquisition ceiling blocks additional external work, not permitted
    # processing of original text already retained before reaching that ceiling.
    c.round = c.config.max_rounds
    original_round = c.round
    queries = recorded_queries()
    coverage = {
        "complete": False,
        "requirements": [
            {
                "requirement_id": "req-1",
                "state": "unresolved",
                "satisfied": False,
                "additional_research_justified": True,
                "gaps": [],
            }
        ],
        "followup_queries": [q.model_dump(mode="json") for q in queries],
        "question_gaps": [],
        "gaps": [],
        "stop_reason": "requirements_unresolved",
    }
    await c.checkpoint(
        "acquisition_question_state",
        {
            "coverage": coverage,
            "known_sources_prepared": True,
            "pending_processing": [],
            "gap_leads": [],
        },
    )
    processed_calls = []

    async def inputs(*args, **kwargs):
        c.inputs = {"document_manifests": []}

    async def assess(*args, **kwargs):
        # This is routing validation, not a fabricated scientific assessment.
        return dict(coverage)

    async def extract(controller, **kwargs):
        assert kwargs["source_document_ids"]
        processed_calls.append(kwargs)
        return {"pending_available": 0}

    async def verify(controller, **kwargs):
        assert kwargs["new_only"] is True
        return {"remaining_selected_links": 0}

    async def report(*args, **kwargs):
        return "SIMULATED routing-test report; no scientific findings were generated."

    async def critic(*args, **kwargs):
        return {"reviews": [], "gaps": [], "status": "deferred"}

    monkeypatch.setattr(c, "load_inputs", inputs)
    monkeypatch.setattr(acquisition.answers, "assess_questions", assess)
    monkeypatch.setattr(acquisition.answers, "render_answer_report", report)
    monkeypatch.setattr(acquisition.answers, "review_material_conclusions", critic)
    monkeypatch.setattr(acquisition.evidence, "extract", extract)
    monkeypatch.setattr(acquisition.evidence, "verify", verify)
    outcome = await c.run({}, [], ProjectResearchConfig())
    state = await load_question_state(c)
    assert not outcome.technical_failure
    assert not outcome.complete and not outcome.coverage["complete"]
    assert len(state["retained_source_reuse"]) == 4
    # Reworded duplicate requests queue each document once. Lack of simulated
    # answer progress stops this test after one frontier; the other stays durable.
    assert len(processed_calls) == 1 and len(state["pending_processing"]) == 1
    assert not c.engine.search_client.calls and not c.engine.acquisition_retriever.calls
    assert not c.queries and not c.search_uses and c.round == original_round
