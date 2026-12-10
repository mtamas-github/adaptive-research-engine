"""DNS resolution failures inside the safe fetcher: a nonexistent host fails one
acquisition (not retried), a temporary resolver failure is retryable, address
checks and redirect restrictions are unchanged, and research continues.

Providers are simulated; no network is used."""

from __future__ import annotations

import socket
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
from research_engine.services.retrieval import HOST_NOT_FOUND

GOOD = "good.example.org"
MISSING = "missing.example.org"
FLAKY = "flaky.example.org"
PRIVATE = "private.example.org"


def resolver(calls: list[str] | None = None):
    async def resolve(host: str, port: int, **_: Any) -> list[Any]:
        if calls is not None:
            calls.append(host)
        if host == MISSING:
            raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")
        if host == FLAKY:
            raise socket.gaierror(socket.EAI_AGAIN, "temporary failure in name resolution")
        if host == PRIVATE:
            return [(None, None, None, None, ("10.0.0.7", port))]
        if host == "unencodable.example.org":
            raise UnicodeError("label invalid")
        return [(None, None, None, None, ("93.184.216.34", port))]

    return resolve


def site(seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.headers['host']}{request.url.path}")
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": f"https://{MISSING}/x"})
        if request.url.path == "/inside":
            return httpx.Response(302, headers={"location": f"https://{PRIVATE}/x"})
        body = f"<html><head><title>{request.url.path}</title></head><body><p>Fact [c1].</p></body></html>"
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    return httpx.MockTransport(handler)


def fetcher(seen: list[str], policy: SourcePolicy | None = None) -> SafeFetch:
    return SafeFetch(policy or open_web(), transport=site(seen), resolver=resolver())


# --------------------------------------------------------------------------- fetcher


async def test_a_nonexistent_host_fails_without_retry_and_requests_nothing():
    seen: list[str] = []
    with pytest.raises(ProviderError) as raised:
        await fetcher(seen).fetch(f"https://{MISSING}/page")
    assert not raised.value.retryable and HOST_NOT_FOUND in str(raised.value)
    assert seen == []  # neither robots.txt nor the page was requested
    assert classify(None, str(raised.value)) == "not_found"


async def test_a_temporary_resolver_failure_is_retryable_and_not_cached():
    fetch = fetcher([])
    with pytest.raises(ProviderError) as raised:
        await fetch.fetch(f"https://{FLAKY}/page")
    assert raised.value.retryable
    assert fetch.robots == {}  # nothing cached: a later attempt resolves again
    assert classify(None, str(raised.value)) == "transient"


async def test_a_redirect_to_a_nonexistent_host_is_never_requested():
    seen: list[str] = []
    with pytest.raises(ProviderError) as raised:
        await fetcher(seen).fetch(f"https://{GOOD}/moved")
    assert not raised.value.retryable
    assert seen == [f"{GOOD}/robots.txt", f"{GOOD}/moved"]


async def test_address_checks_and_unencodable_names_are_unchanged():
    seen: list[str] = []
    page = await fetcher(seen).fetch(f"https://{GOOD}/inside")  # redirects to 10.0.0.7
    assert page.status == 0 and not page.body  # refused as before, never requested
    assert f"{PRIVATE}/x" not in seen
    with pytest.raises(ProviderError) as raised:
        await fetcher([]).fetch("https://unencodable.example.org/x")
    assert not raised.value.retryable
    ok = await fetcher([]).fetch(f"https://{GOOD}/page")
    assert ok.status == 200


# --------------------------------------------------------------------------- pipeline


@PHASE_3[0]
async def test_failed_dns_acquisitions_are_settled_recorded_and_bounded(harness):
    brief = replace(harness.brief(), source_policy=open_web())
    s = await stage(harness, brief=brief)
    s = replace(s, fetch=fetcher([], brief.source_policy))
    query = Query("q", "en", ("c1",))
    urls = [f"https://{MISSING}/a", f"https://{FLAKY}/a", f"https://{GOOD}/a"]
    summary = await retain(s, [Candidate(u, "", query) for u in urls])

    assert summary.outcomes[urls[0]].status == "failed"
    assert not summary.outcomes[urls[0]].recoverable
    assert summary.outcomes[urls[1]].recoverable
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
    kinds = {a.url: a.kind for a in (await load(harness.database, brief.project_id)).attempts}
    assert kinds[urls[0]] == "not_found" and kinds[urls[1]] == "transient"


@PHASE_3[0]
async def test_research_continues_past_dns_failures_and_writes_its_report(harness):
    """A search returns a nonexistent host first and a temporarily unresolvable one
    second; the run goes on, the good pages are processed and the report is written."""
    hits = [f"https://{MISSING}/kit", f"https://{FLAKY}/kit", f"https://{GOOD}/kit"]
    web = FakeWeb(
        pages={url: html("Kit", "Rates [c1] [c2].") for url in hits},
        results_by_term={"kit": hits},
    )
    model = ScriptedModel(handlers(planner=lambda r: _plan("media kit")))
    seen: list[str] = []
    brief = replace(
        harness.brief(max_rounds=3), required_languages=("en",), source_policy=open_web()
    )
    deps = replace(harness.deps(model, web), fetch=fetcher(seen, brief.source_policy))

    outcome = await run(brief, deps)

    assert outcome.documents >= 1 and outcome.verified_links >= 1
    assert outcome.report in {ReportKind.NARRATIVE, ReportKind.PARTIAL_NARRATIVE}
    assert outcome.report_markdown
    assert not any(MISSING in s for s in seen)  # never requested
    history = await load(harness.database, brief.project_id)
    missing = [a for a in history.attempts if a.url == hits[0]]
    flaky = [a for a in history.attempts if a.url == hits[1]]
    assert [a.kind for a in missing] == ["not_found"]  # not retried
    assert 1 <= len(flaky) <= 2 and {a.kind for a in flaky} == {"transient"}  # bounded


def _plan(text: str) -> Any:
    from research_engine.pipeline.schemas import PlannedQuery, QueryPlan

    return QueryPlan(queries=[PlannedQuery(text=text, language="en", criterion_ids=["c1", "c2"])])
