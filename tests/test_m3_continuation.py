"""Existing linked continuation and actual M3 redirect receipts; no provider calls."""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path

import pytest
from test_acquisition_controller import controller as controller
from test_canonical_continuation_lifecycle import continuation as continuation

from research_engine.acquisition_config import SourcePermission
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    ResearchRun,
    Source,
    SourcePassage,
)
from research_engine.services.acquisition import PROTOCOL
from research_engine.services.acquisition_store import digest
from research_engine.services.document_text import ProvenanceViolation

FIXTURE = Path(__file__).parent / "fixtures/m3-continuation/redirect-receipts.json"


@pytest.mark.parametrize("allow_acquisition", [False, True])
async def test_existing_continuation_records_explicit_original_acquisition_scope(
    database, continuation, allow_acquisition
):
    c = continuation
    task = await c.engine.create_continuation(
        c.run_id, **c.kwargs, allow_acquisition=allow_acquisition
    )
    repeated = await c.engine.create_continuation(
        c.run_id, **c.kwargs, allow_acquisition=allow_acquisition
    )
    assert repeated.id == task.id
    assert task.provenance["research_continuation"]["retained_only"] is not allow_acquisition
    async with database.transaction() as session:
        run = await session.get(ResearchRun, c.run_id)
        assert run.provenance["resource_revisions"][-1]["retained_only"] is not allow_acquisition
        assert run.settings["limits"]["max_cost"] == 1
        assert run.wave == 1 and run.active_seconds == 200


@pytest.mark.parametrize("corrupt_alias", [False, True])
async def test_actual_m3_http_https_receipts_restore_only_recorded_original_identity(
    controller, corrupt_alias
):
    c = controller
    data = json.loads(FIXTURE.read_text())
    ids = {
        value["id"]: uuid.uuid4() for value in [data["source"], data["document"], *data["passages"]]
    }
    c.config.permissions = [
        SourcePermission.model_validate(data["document"]["provenance"]["permission"])
    ]
    c.engine.config.acquisition = c.config.model_copy(deep=True)
    c.config_hash = c.engine.config.fingerprint()
    async with c.engine.db.transaction() as session:
        source = data["source"]
        session.add(
            Source(
                project_id=c.project_id,
                id=ids[source["id"]],
                **{
                    k: source[k]
                    for k in [
                        "original_url",
                        "canonical_url",
                        "title",
                        "publisher",
                        "jurisdiction",
                        "content_hash",
                        "retrieval_status",
                        "provenance",
                    ]
                },
            )
        )
        await session.flush()
        doc = data["document"]
        session.add(
            AcquisitionDocument(
                project_id=c.project_id,
                id=ids[doc["id"]],
                source_id=ids[doc["source_id"]],
                original_document_id=None,
                **{
                    k: doc[k]
                    for k in [
                        "raw_content_hash",
                        "text_hash",
                        "policy_hash",
                        "byte_size",
                        "provenance",
                    ]
                },
            )
        )
        await session.flush()
        for row in data["passages"]:
            session.add(
                SourcePassage(
                    project_id=c.project_id,
                    id=ids[row["id"]],
                    source_id=ids[row["source_id"]],
                    acquisition_document_id=ids[row["acquisition_document_id"]],
                    **{
                        k: row[k]
                        for k in [
                            "content_hash",
                            "text",
                            "locator",
                            "start_offset",
                            "end_offset",
                            "provenance",
                        ]
                    },
                )
            )
        for index, entry in enumerate(data["receipts"]):
            request = copy.deepcopy(entry["request"])
            request.update(config_hash=c.config_hash, controller_protocol=PROTOCOL)
            if corrupt_alias and index == 1:
                request["url"] = "https://www.ksh.hu/unrelated-unrecorded-path"
            content_hash, location = c.engine.artifacts.put(
                c.project_id, json.dumps(request).encode()
            )
            receipt = copy.deepcopy(entry["output"])
            receipt["source_id"] = str(ids[receipt["source_id"]])
            receipt["document_id"] = str(ids[receipt["document_id"]])
            receipt["passage_ids"] = [str(ids[p]) for p in receipt["passage_ids"]]
            session.add(
                AgentExecution(
                    project_id=c.project_id,
                    run_id=c.run_id,
                    task_id=c.task_id,
                    agent="acquisition_fetch",
                    operation_key=f"{c.task_id}:fetch:{digest(request['url'])}",
                    status="completed",
                    output=receipt,
                    provenance={
                        "request_artifact": {"content_hash": content_hash, "location": location}
                    },
                )
            )
    if corrupt_alias:
        with pytest.raises(ProvenanceViolation, match="document identity"):
            await c.restore()
    else:
        await c.restore()
        assert len(c.documents) == 2
        assert len(await c.usable_sources()) == 1
    assert not c.engine.search_client.calls and not c.engine.acquisition_retriever.calls
