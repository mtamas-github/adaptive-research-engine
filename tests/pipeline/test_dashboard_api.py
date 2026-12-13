"""The dashboard HTTP API over a disposable database: contracts, safeguards and the
read views over a recorded run. Offline only; no provider is reachable."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from dashboard_support import config, item, worker
from fastapi import FastAPI
from sqlalchemy import delete

from research_engine.api.app import create_app
from research_engine.config import Settings
from research_engine.db.models import Base, ResearchProject
from research_engine.db.session import Database
from research_engine.pipeline.brief_file import brief_from_data

pytestmark = pytest.mark.integration
ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture
async def client(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.delenv("ARE_API_TOKEN", raising=False)
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", headers={"Origin": ORIGIN}
        ) as http:
            yield http


def ok(response: httpx.Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def authority(**extra: Any) -> dict[str, Any]:
    return {"allow_paid": True, "approved_models": sorted(config().models), **extra}


async def draft_with(client: httpx.AsyncClient, pid: str, *items: dict[str, Any]) -> dict[str, Any]:
    plan = ok(await client.post(f"/api/projects/{pid}/plans", json={}), 201)
    detail = ok(await client.get(f"/api/plans/{plan['id']}"))
    content = {**detail["content"], "investigations": list(items)}
    return ok(
        await client.put(
            f"/api/plans/{plan['id']}", json={"content": content, "version": detail["version"]}
        )
    )


async def test_project_plan_approval_and_brief_export(
    client: httpx.AsyncClient, database: Database
) -> None:
    created = ok(
        await client.post(
            "/api/projects",
            json={
                "name": f"dashboard-api-{uuid.uuid4()}",
                "workspace": {
                    "objective": "Synthetic objective",
                    "scope": {"jurisdiction": "Hungary", "languages": ["en"]},
                },
            },
        ),
        201,
    )
    pid = created["id"]
    try:
        empty = ok(await client.post(f"/api/projects/{pid}/plans", json={}), 201)
        refused = await client.post(f"/api/plans/{empty['id']}/approve", json={})
        assert refused.status_code == 409 and "no investigation" in refused.json()["detail"]

        plan = await draft_with(client, pid, item("alpha"), item("beta", depends_on=("alpha",)))
        assert not [i for i in plan["issues"] if i["level"] == "blocker"], plan["issues"]
        stale = await client.put(
            f"/api/plans/{plan['id']}",
            json={"content": plan["content"], "version": plan["version"] - 1},
        )
        assert stale.status_code == 409

        approved = ok(await client.post(f"/api/plans/{plan['id']}/approve", json={}))
        assert approved["status"] == "approved"
        states = {s["key"]: s for s in approved["states"]}
        assert states["alpha"]["eligible"] and not states["beta"]["eligible"]
        assert states["beta"]["unmet_prerequisites"] == ["alpha"]
        # Approval dispatches nothing and queues nothing.
        assert ok(await client.get(f"/api/jobs?project_id={pid}")) == []

        brief = await client.get(f"/api/plans/{plan['id']}/briefs/alpha")
        assert brief.status_code == 200 and "attachment" in brief.headers["content-disposition"]
        loaded = brief_from_data(yaml.safe_load(brief.text), Path("config/brief.yaml"), config())
        assert loaded.brief.question.startswith("What does the synthetic fixture")
        assert str(loaded.brief.limits.max_usd) == "0.50"

        locked = await client.put(f"/api/plans/{plan['id']}", json={"content": plan["content"]})
        assert locked.status_code == 409
        archived = ok(await client.patch(f"/api/projects/{pid}", json={"status": "archived"}))
        assert archived["status"] == "archived"
    finally:
        async with database.transaction() as session:
            for table in reversed(Base.metadata.sorted_tables):
                if "project_id" in table.c:
                    await session.execute(delete(table).where(table.c.project_id == uuid.UUID(pid)))
            await session.execute(
                delete(ResearchProject).where(ResearchProject.id == uuid.UUID(pid))
            )


async def test_submission_is_idempotent_and_cancellable(
    client: httpx.AsyncClient, project: ResearchProject, database: Database
) -> None:
    from dashboard_support import workspace

    await workspace(database, project)
    pid = str(project.id)
    plan = await draft_with(client, pid, item("alpha"))
    ok(await client.post(f"/api/plans/{plan['id']}/approve", json={}))
    run_url = f"/api/plans/{plan['id']}/items/alpha/run"

    unpaid = await client.post(
        run_url, json={"authority": {"allow_paid": False}, "idempotency_key": "unpaid-000001"}
    )
    assert unpaid.status_code == 409

    body = {"authority": authority(), "idempotency_key": "submit-0000001"}
    first = ok(await client.post(run_url, json=body), 202)
    again = ok(await client.post(run_url, json=body), 202)
    assert first["id"] == again["id"] and first["status"] == "queued"
    assert first["authority"]["max_usd"] == "0.50"
    assert "fingerprint" not in first["authority"]
    second = await client.post(run_url, json={**body, "idempotency_key": "submit-0000002"})
    assert second.status_code == 409

    cancelled = ok(await client.post(f"/api/jobs/{first['id']}/cancel", json={}))
    assert cancelled["status"] == "cancelled"
    assert ok(await client.get(f"/api/reviews?project_id={pid}"))["items"] == []


async def test_safeguards(
    client: httpx.AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cross = await client.post(
        "/api/projects", json={"name": "x"}, headers={"Origin": "https://elsewhere.example"}
    )
    assert cross.status_code == 403
    form = await client.post(
        "/api/projects",
        content="name=x",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert form.status_code == 415
    missing = await client.get("/api/runs/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404
    garbage = await client.get("/api/investigations/not-a-uuid")
    assert garbage.status_code == 404
    system = ok(await client.get("/api/system"))
    assert "api_key" not in str(system).lower() and "password" not in str(system).lower()

    monkeypatch.setenv("ARE_API_TOKEN", "test-token-not-secret")
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as http:
            assert (await http.get("/api/projects")).status_code == 401
            authed = await http.get(
                "/api/projects", headers={"Authorization": "Bearer test-token-not-secret"}
            )
            assert authed.status_code == 200


async def test_read_views_over_a_recorded_run(
    client: httpx.AsyncClient, project: ResearchProject, database: Database, tmp_path: Path
) -> None:
    from dashboard_support import approved_plan

    cfg = config()
    plan_id = await approved_plan(database, project, cfg, item("alpha"))
    pid = str(project.id)
    job = ok(
        await client.post(
            f"/api/plans/{plan_id}/items/alpha/run",
            json={"authority": authority(), "idempotency_key": "read-views-0001"},
        ),
        202,
    )
    await worker(database, cfg, tmp_path).step()
    finished = next(
        j for j in ok(await client.get(f"/api/jobs?project_id={pid}")) if j["id"] == job["id"]
    )
    assert finished["status"] == "completed", finished["error"]
    run_id = finished["run_id"]

    overview = ok(await client.get(f"/api/projects/{pid}"))
    assert overview["plan"]["id"] == str(plan_id)
    investigations = ok(await client.get(f"/api/projects/{pid}/investigations"))
    assert len(investigations) == 1
    detail = ok(await client.get(f"/api/investigations/{investigations[0]['id']}"))
    assert detail["continuable"] is True
    assert [e["id"] for e in detail["executions"]] == [run_id]
    run = ok(await client.get(f"/api/runs/{run_id}"))
    assert run["kind"] == "pipeline" and run["state"] in {"completed", "failed"}
    assert run["jobs"][0]["id"] == job["id"]
    for path in (
        "findings",
        "sources",
        "gaps",
        "conflicts",
        "documents",
        "runs",
        "resources",
        "consolidation",
        "configuration",
    ):
        ok(await client.get(f"/api/projects/{pid}/{path}"))
    ok(await client.get("/api/runs?active=true"))
    ok(await client.get("/api/models"))

    plan = ok(await client.get(f"/api/plans/{plan_id}"))
    state = plan["states"][0]
    assert state["investigation_id"] == investigations[0]["id"]
    assert state["job"] is None

    note = await client.post(
        f"/api/projects/{pid}/assessments",
        json={"text": "My own reading.", "assumptions": ["synthetic"]},
    )
    assert note.status_code == 201
    assert (
        ok(await client.get(f"/api/projects/{pid}/consolidation"))["assessments"][0]["text"]
        == "My own reading."
    )
