from __future__ import annotations

import json
import uuid
from unittest.mock import patch

import httpx
import pytest
from test_acquisition import seed_native

from research_engine.acquisition_config import AcquisitionConfig, SourcePermission
from research_engine.config import Configuration
from research_engine.db.models import (
    InvestigationPlan,
    ResearchRun,
    ResearchTask,
)
from research_engine.services.acquisition_store import save_document
from research_engine.services.reporting import project_snapshot, publication_snapshot
from research_engine.services.research_continuation import prepare_continuation
from research_engine.services.retrieval import SafeRetriever, UnsafeURL
from research_engine.services.reviews import resolve_review


async def research_engine(database, project, settings):
    engine, recording, run, task = await seed_native(database, project, settings)
    engine.config.workflow.research_only = True
    async with database.transaction() as session:
        row = await session.get(ResearchRun, run.id)
        row.settings = engine.config.model_dump(mode="json")
        row.config_hash = engine.config.fingerprint()
    return engine, recording, run, task


async def test_research_only_runs_factual_critic_and_never_commercial_agents(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await research_engine(database, project, settings)
        await engine.invoke(run.id)
        data = await project_snapshot(database, project.id)
        assert next(t for t in data["tasks"] if t["id"] == str(task.id))["status"] == "completed"
        schemas = [c["schema"] for c in rec.model_calls]
        assert schemas.count("Critique") == 2
        assert (
            "DecisionAnalysis" not in schemas
            and "StrategicPlan" not in schemas
            and "Synthesis" not in schemas
        )
        assert len(rec.searches) == 3 and rec.writer_calls == 1
        assert not data["decisions"]
        assert data["project_documents"] and all(
            d["level"] != "strategic" for d in data["project_documents"]
        )
        assert any(
            r["status"] == "pending" and r["context"].get("research_only") for r in data["reviews"]
        )
        for role in ["analyst", "director", "synthesis"]:
            with pytest.raises(ValueError, match="Research-only"):
                await engine._operation_preflight(project.id, run.id, task.id, role, None)
        assert all(
            c["context"].get("factual_critique")
            for c in rec.model_calls
            if c["schema"] == "CoverageAssessment"
        )


async def test_partial_research_keeps_criticism_and_persistent_documentation(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await research_engine(database, project, settings)
        engine.config.acquisition.max_rounds = 1
        async with database.transaction() as session:
            row = await session.get(ResearchRun, run.id)
            row.settings = engine.config.model_dump(mode="json")
            row.config_hash = engine.config.fingerprint()
        await engine.invoke(run.id)
        data = await project_snapshot(database, project.id)
        row = next(t for t in data["tasks"] if t["id"] == str(task.id))
        assert (
            row["status"] == "blocked" and not row["provenance"]["acquisition_coverage"]["complete"]
        )
        assert row["provenance"]["factual_critique"]
        assert data["project_documents"] and not data["decisions"]
        assert not any(e["agent"] == "analyst" for e in data["execution_history"])


async def test_factual_critical_blocker_cannot_be_overridden_by_complete_coverage(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, run, task = await research_engine(database, project, settings)
        recorded = rec.model_response

        def response(request):
            result = recorded(request)
            if json.loads(request.content)["response_format"]["json_schema"]["name"] == "Critique":
                body = result.json()
                critique = json.loads(body["choices"][0]["message"]["content"])
                critique.update(
                    critical_blocker=True,
                    rationale="Effective date requires further factual investigation",
                )
                body["choices"][0]["message"]["content"] = json.dumps(critique)
                return httpx.Response(200, json=body, request=request)
            return result

        engine.agents.transport = httpx.MockTransport(response)
        await engine.invoke(run.id)
        data = await project_snapshot(database, project.id)
        row = next(t for t in data["tasks"] if t["id"] == str(task.id))
        assert row["status"] == "blocked"
        coverage = row["provenance"]["acquisition_coverage"]
        assert all(r["satisfied"] for r in coverage["requirements"])
        assert not coverage["complete"] and any(
            "Factual critical blocker" in g for g in coverage["gaps"]
        )
        assert not data["decisions"] and not data["contradictions"]


def test_permission_classes_are_declarations_not_domain_approvals():
    config = AcquisitionConfig(
        permissions=[
            SourcePermission(
                domain="restricted.example.org",
                access=False,
                processing=False,
                quotation=False,
                permission_basis="Published automated-access restriction",
            ),
            SourcePermission(
                domain="*",
                license_urls=["https://creativecommons.org/licenses/by/4.0/"],
                full_document=True,
                passages=True,
                permission_basis="Reviewed explicit publisher CC BY 4.0 class",
            ),
        ]
    )
    assert config.permission_for("https://new.example.org/work") is None
    rule = config.permission_for(
        "https://new.example.org/work", ["https://creativecommons.org/licenses/by/4.0/"]
    )
    assert rule and rule.full_document and rule.processing and not rule.redistribution
    assert not config.permission_for(
        "https://restricted.example.org/work", rule.license_urls
    ).access
    with pytest.raises(UnsafeURL):
        config.check_access("https://restricted.example.org/work")


async def test_source_access_restriction_is_checked_before_redirect_dispatch():
    config = AcquisitionConfig(
        permissions=[
            SourcePermission(
                domain="restricted.example.org",
                access=False,
                processing=False,
                permission_basis="Explicit access restriction",
            )
        ]
    )
    requests = []

    async def resolver(*args, **kwargs):
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    def response(request):
        requests.append(request)
        return httpx.Response(
            302, headers={"location": "https://restricted.example.org/original"}, request=request
        )

    retriever = SafeRetriever(
        transport=httpx.MockTransport(response), resolver=resolver, url_guard=config.check_access
    )
    with pytest.raises(UnsafeURL):
        await retriever.retrieve_document("https://allowed.example.org/original")
    assert len(requests) == 1


async def test_genuine_continuation_is_idle_reviewed_and_history_preserving(
    database, project, settings
):
    with patch.dict(
        "os.environ", {"ARE_OFFLINE_MODEL_KEY": "offline", "ARE_OFFLINE_SEARCH_KEY": "offline"}
    ):
        engine, rec, parent, source = await research_engine(database, project, settings)
        async with database.transaction() as session:
            row = await session.get(ResearchRun, parent.id)
            row.status = "completed"
            row.wave = 2
            row.active_seconds = 123
            old = await session.get(ResearchTask, source.id)
            old.status = "blocked"
            old.attempt_count = 1
            old.error = "Old technical failure"
            old.provenance = {**old.provenance, "run_id": str(parent.id)}
            session.add(
                InvestigationPlan(
                    project_id=project.id,
                    run_id=parent.id,
                    event_key="approved-fixture-initial",
                    stage="initial",
                    version=1,
                    status="applied",
                    payload={"strategy": "Approved question", "rationale": "Fixture"},
                    context={},
                    applied_changes={},
                )
            )
        cfg = engine.config.model_copy(deep=True)
        cfg.limits.task_cost = 5
        cfg.limits.max_cost = 5
        cfg.limits.max_tasks = 30
        cfg.limits.max_waves = 3
        cfg.limits.max_seconds = 7200
        cfg.research.timeout = 5400
        preview = await prepare_continuation(
            database,
            settings,
            project.id,
            source.id,
            cfg,
            note="Approved research-only technical continuation",
            apply=False,
        )
        assert not preview["applied"]
        result = await prepare_continuation(
            database,
            settings,
            project.id,
            source.id,
            cfg,
            note="Approved research-only technical continuation",
            apply=True,
        )
        assert result["status"] == "review" and not result["paid_calls_executed"]
        data = await project_snapshot(database, project.id)
        old = next(t for t in data["tasks"] if t["id"] == str(source.id))
        new = next(t for t in data["tasks"] if t["id"] == result["task_id"])
        assert old["error"] == "Old technical failure" and old["attempt_count"] == 1
        assert (
            new["text"] == old["text"] and new["completion_criteria"] == old["completion_criteria"]
        )
        assert (
            new["provenance"]["retry_of"] == str(source.id)
            and float(new["provenance"]["approved_allocation"]) == 5
        )
        assert next(r for r in data["runs"] if r["id"] == str(parent.id))["wave"] == 2
        assert all(b["reserved"] == "0.000000" for b in data["budgets"])
        assert not data["execution_history"] and not data["usage"] and not rec.model_calls
        pending = next(r for r in data["runs"] if r["id"] == result["run_id"])
        engine.config = Configuration.model_validate(pending["settings"])
        with pytest.raises(ValueError, match="source-policy review"):
            await engine.invoke(uuid.UUID(result["run_id"]), resume=True)
        assert not rec.model_calls and not rec.searches
        review_id = uuid.UUID(result["review_id"])
        await resolve_review(
            database, review_id, "approved", note="Reviewed fixture-owned source policy only"
        )
        async with database.transaction() as session:
            ready = await session.get(ResearchRun, uuid.UUID(result["run_id"]))
            assert ready.status == "created"
            reviewed = Configuration.model_validate(ready.settings)
            assert all(p.review_status == "trusted" for p in reviewed.acquisition.permissions)
        assert not (await project_snapshot(database, project.id))["decisions"]
        engine.config = reviewed
        engine.agents.config = reviewed
        engine.evidence_writer = rec.writer(reviewed)
        await engine.invoke(uuid.UUID(result["run_id"]), resume=True)
        after = await project_snapshot(database, project.id)
        new_run = next(r for r in after["runs"] if r["id"] == result["run_id"])
        retry = next(t for t in after["tasks"] if t["id"] == result["task_id"])
        assert new_run["wave"] == 1 and retry["status"] == "completed"
        assert next(r for r in after["runs"] if r["id"] == str(parent.id))["wave"] == 2
        assert next(t for t in after["tasks"] if t["id"] == str(source.id))["attempt_count"] == 1
        assert not after["decisions"] and all(b["reserved"] == "0.000000" for b in after["budgets"])
        assert not any(
            c["schema"] in {"DecisionAnalysis", "StrategicPlan", "Synthesis"}
            for c in rec.model_calls
        )
        exports = list(
            (settings.artifact_dir / result["run_id"] / "research-only").glob("*/manifest.json")
        )
        assert len(exports) == 1
        assert (exports[0].parent / "research/research-report.md").is_file()
        assert (exports[0].parent / "technical/expenditure-and-budget.json").is_file()


async def test_publisher_license_metadata_excludes_arbitrary_body_links():
    async def resolver(*args, **kwargs):
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    def response(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "link": '</licence>; rel="license"'},
            content=b'<html><head><link rel="license" href="https://creativecommons.org/licenses/by/4.0/"></head><body><a href="https://creativecommons.org/publicdomain/zero/1.0/">Unrelated citation</a></body></html>',
            request=request,
        )

    result = await SafeRetriever(
        transport=httpx.MockTransport(response), resolver=resolver
    ).retrieve_document("https://new.example.org/work")
    assert result.license_urls == [
        "https://new.example.org/licence",
        "https://creativecommons.org/licenses/by/4.0/",
    ]


async def test_document_restriction_holds_original_and_passages(database, project, settings):
    engine, _, _, _ = await research_engine(database, project, settings)
    config = AcquisitionConfig(
        permissions=[
            SourcePermission(
                domain="official.example.org",
                full_document=True,
                passages=True,
                permission_basis="Publisher-owned material only",
                restriction_markers=["Third-party material: all rights reserved"],
            )
        ]
    )
    result = await save_document(
        engine,
        project.id,
        "https://official.example.org/report",
        "Original",
        b"Third-party material: all rights reserved. Material text.",
        config,
    )
    data = await project_snapshot(database, project.id)
    doc = next(d for d in data["acquisition_documents"] if d["id"] == result.document_id)
    assert not data["source_passages"] and not doc["original_document_id"]
    assert any("restriction found" in reason for reason in doc["provenance"]["limitations"])


def test_publication_permissions_withhold_quoted_and_redistributed_originals():
    data = {
        "acquisition_documents": [
            {"id": "d", "provenance": {"permission": {"quotation": False, "redistribution": False}}}
        ],
        "source_passages": [{"acquisition_document_id": "d", "text": "Private original"}],
        "evidence": [
            {
                "claim_id": "c",
                "excerpt": "Private original",
                "provenance": {"acquisition_document_id": "d"},
            }
        ],
        "execution_history": [{"output": {"raw": "Private original"}}],
        "documents": [{"location": "private"}],
        "artifacts": [{"location": "private"}],
    }
    copy = publication_snapshot(data, redistribution=True)
    assert (
        copy["source_passages"][0]["text"] is None and "withheld" in copy["evidence"][0]["excerpt"]
    )
    assert "Private original" not in json.dumps(copy)
    assert data["source_passages"][0]["text"] == "Private original"
