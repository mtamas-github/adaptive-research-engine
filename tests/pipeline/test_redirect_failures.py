"""Redirects without a usable destination inside the safe fetcher: a missing or
empty Location header, a malformed destination or a loop fails only that one
acquisition (not retried, classified unreadable), unsafe destinations are refused
as before, and research continues to its report.

Providers are simulated; no network is used."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest
from pipeline_fakes import FakeWeb, ScriptedModel, html
from pipeline_harness import PHASE_3, handlers
from sqlalchemy import select
from test_open_web_policy import open_web
from test_stages import stage

from research_engine.db.models import AgentExecution, UsageRecord
from research_engine.pipeline.adapters import SafeFetch
from research_engine.pipeline.brief import SourcePolicy
from research_engine.pipeline.discovery import Candidate, Query
from research_engine.pipeline.errors import ProviderError
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import ReportKind
from research_engine.pipeline.outcomes import classify, load
from research_engine.pipeline.retain import retain
from research_engine.services.retrieval import INVALID_REDIRECT

SITE = "site.example.org"
BROKEN = {
    "/none": httpx.Response(301),  # no Location header at all
    "/empty": httpx.Response(302, headers={"location": "  "}),
    "/bad": httpx.Response(302, headers={"location": "http://[bad"}),
    "/loop": httpx.Response(302, headers={"location": "/loop2"}),
    "/loop2": httpx.Response(307, headers={"location": "/loop"}),
    "/self": httpx.Response(308, headers={"location": "/self"}),
}
REFUSED = {
    "/ftp": httpx.Response(302, headers={"location": "ftp://site.example.org/x"}),
    "/creds": httpx.Response(302, headers={"location": "https://u:p@site.example.org/x"}),
    "/port": httpx.Response(302, headers={"location": "https://site.example.org:8443/x"}),
    "/inside": httpx.Response(302, headers={"location": "https://10.0.0.7/x"}),
}


async def resolver(host: str, port: int, **_: Any) -> list[Any]:
    return [(None, None, None, None, ("93.184.216.34", port))]


def site(seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        if request.url.path == "/moved":
            return httpx.Response(301, headers={"location": "/target"})
        if request.url.path == "/to-private":
            return httpx.Response(302, headers={"location": "/private/page"})
        if request.url.path in BROKEN:
            return BROKEN[request.url.path]
        if request.url.path in REFUSED:
            return REFUSED[request.url.path]
        body = "<html><head><title>Kit</title></head><body><p>Rates [c1] [c2].</p></body></html>"
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    return httpx.MockTransport(handler)


def fetcher(seen: list[str], policy: SourcePolicy | None = None) -> SafeFetch:
    return SafeFetch(policy or open_web(), transport=site(seen), resolver=resolver)


# --------------------------------------------------------------------------- fetcher


@pytest.mark.parametrize("path", sorted(BROKEN))
async def test_a_redirect_without_a_usable_destination_fails_only_that_fetch(path):
    seen: list[str] = []
    with pytest.raises(ProviderError) as raised:
        await fetcher(seen).fetch(f"https://{SITE}{path}")
    assert not raised.value.retryable
    assert str(raised.value).startswith(INVALID_REDIRECT)
    assert classify(None, str(raised.value)) == "unreadable"
    assert len(seen) <= 3  # robots.txt plus at most the two hops of the loop


def test_each_failure_names_its_reason():
    async def reason(path: str) -> str:
        with pytest.raises(ProviderError) as raised:
            await fetcher([]).fetch(f"https://{SITE}{path}")
        return str(raised.value)

    import asyncio

    assert "no destination" in asyncio.run(reason("/none"))
    assert "no destination" in asyncio.run(reason("/empty"))
    assert "malformed destination" in asyncio.run(reason("/bad"))
    assert "loop back to" in asyncio.run(reason("/loop"))


@pytest.mark.parametrize("path", sorted(REFUSED))
async def test_unsafe_redirect_destinations_are_refused_as_before(path):
    seen: list[str] = []
    page = await fetcher(seen).fetch(f"https://{SITE}{path}")
    assert page.status == 0 and not page.body  # the existing refusal, never requested
    assert seen == ["/robots.txt", path]


async def test_valid_redirects_and_robots_checks_on_each_hop_are_unchanged():
    seen: list[str] = []
    page = await fetcher(seen).fetch(f"https://{SITE}/moved")
    assert page.status == 200 and page.final_url == f"https://{SITE}/target"
    assert page.redirect_chain == (f"https://{SITE}/moved", f"https://{SITE}/target")
    blocked = await fetcher(seen).fetch(f"https://{SITE}/to-private")
    assert blocked.blocked and "/private/page" not in seen  # robots.txt still applies


# --------------------------------------------------------------------------- pipeline


@PHASE_3[0]
async def test_failed_redirects_are_settled_recorded_and_not_retried(harness):
    brief = replace(harness.brief(), source_policy=open_web())
    s = await stage(harness, brief=brief)
    s = replace(s, fetch=fetcher([], brief.source_policy))
    query = Query("q", "en", ("c1",))
    urls = [f"https://{SITE}/none", f"https://{SITE}/loop", f"https://{SITE}/good"]
    summary = await retain(s, [Candidate(u, "", query) for u in urls])

    for url in urls[:2]:
        assert summary.outcomes[url].status == "failed"
        assert not summary.outcomes[url].recoverable
    assert summary.outcomes[urls[2]].status == "retained"
    async with harness.database.transaction() as session:
        rows = (
            await session.execute(
                select(AgentExecution.status, AgentExecution.error, UsageRecord.cost)
                .join(UsageRecord, UsageRecord.operation_key == AgentExecution.operation_key)
                .where(AgentExecution.run_id == s.run.run_id, AgentExecution.agent == "fetch")
            )
        ).all()
    assert len(rows) == 3 and all(cost == 0 for _, _, cost in rows)  # every fetch settled
    assert sorted(status for status, _, _ in rows) == ["completed", "failed", "failed"]
    assert all(INVALID_REDIRECT in (error or "") for status, error, _ in rows if status == "failed")
    kinds = {a.url: a.kind for a in (await load(harness.database, brief.project_id)).attempts}
    assert kinds[urls[0]] == "unreadable" and kinds[urls[1]] == "unreadable"


@PHASE_3[0]
async def test_research_continues_past_a_malformed_redirect_and_writes_its_report(harness):
    """A search returns a page whose redirect has no destination first; the run goes
    on, the good page is processed and the report is written."""
    hits = [f"https://{SITE}/none", f"https://{SITE}/bad", f"https://{SITE}/kit"]
    web = FakeWeb(
        pages={url: html("Kit", "Rates [c1] [c2].") for url in hits},
        results_by_term={"kit": hits},
    )
    model = ScriptedModel(handlers(planner=lambda r: _plan("media kit")))
    brief = replace(
        harness.brief(max_rounds=3), required_languages=("en",), source_policy=open_web()
    )
    deps = replace(harness.deps(model, web), fetch=fetcher([], brief.source_policy))

    outcome = await run(brief, deps)

    assert outcome.documents >= 1 and outcome.verified_links >= 1
    assert outcome.report in {ReportKind.NARRATIVE, ReportKind.PARTIAL_NARRATIVE}
    assert outcome.report_markdown
    history = await load(harness.database, brief.project_id)
    for url in hits[:2]:
        assert [a.kind for a in history.attempts if a.url == url] == ["unreadable"]  # once


def _plan(text: str) -> Any:
    from research_engine.pipeline.schemas import PlannedQuery, QueryPlan

    return QueryPlan(queries=[PlannedQuery(text=text, language="en", criterion_ids=["c1", "c2"])])
