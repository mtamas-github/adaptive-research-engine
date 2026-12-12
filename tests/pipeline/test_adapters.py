"""Real adapters against mocked HTTP transports: no network, no paid calls."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pipeline_harness import ROLES, profile

from research_engine.config import Configuration
from research_engine.pipeline.adapters import OpenAIModel, SafeFetch, TavilySearch
from research_engine.pipeline.brief import Mode, SourcePolicy
from research_engine.pipeline.brief_file import load_brief
from research_engine.pipeline.errors import ConfigError, ProviderError
from research_engine.pipeline.schemas import ResearchPlan

ROLES_AGENTS = ("researcher", "extractor", "verifier", "analyst", "synthesis")
PLAN = {"queries": [{"text": "hitel", "language": "hu", "criterion_ids": ["c1"]}]}


def completion(content: str, usage: dict[str, int] | None) -> dict[str, Any]:
    return {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "fictional-offline",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        **({"usage": {**usage, "total_tokens": sum(usage.values())}} if usage else {}),
    }


def model(handler: Any, monkeypatch: pytest.MonkeyPatch) -> OpenAIModel:
    monkeypatch.setenv("OFFLINE_UNUSED", "test-key")
    profiles = {role: profile() for role in ROLES}
    return OpenAIModel(profiles, transport=httpx.MockTransport(handler))


async def test_model_sends_instructions_and_strict_schema(monkeypatch):
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        usage = {"prompt_tokens": 11, "completion_tokens": 7}
        return httpx.Response(200, json=completion(json.dumps(PLAN), usage))

    reply = await model(handler, monkeypatch).complete(
        "planner", {"criteria": []}, ResearchPlan, instructions="Plan searches."
    )

    assert ResearchPlan.model_validate_json(reply.text).queries[0].text == "hitel"
    assert (reply.input_tokens, reply.output_tokens) == (11, 7)
    body = seen[0]
    assert body["messages"][0] == {"role": "system", "content": "Plan searches."}
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["max_completion_tokens"] == 4096


async def test_model_errors_become_provider_errors(monkeypatch):
    for status, retryable in ((429, True), (503, True), (400, False)):
        failing = model(lambda r, s=status: httpx.Response(s, json={"error": {}}), monkeypatch)
        with pytest.raises(ProviderError) as error:
            await failing.complete("planner", {}, ResearchPlan, instructions="x")
        assert (error.value.status, error.value.retryable) == (status, retryable)


async def test_missing_usage_is_reported_as_unknown(monkeypatch):
    replying = model(
        lambda r: httpx.Response(200, json=completion(json.dumps(PLAN), None)), monkeypatch
    )
    reply = await replying.complete("planner", {}, ResearchPlan, instructions="x")
    assert not reply.usage_known


def test_missing_credentials_fail_before_any_call(monkeypatch):
    monkeypatch.delenv("OFFLINE_UNUSED", raising=False)
    with pytest.raises(ConfigError):
        OpenAIModel({"planner": profile()})
    monkeypatch.delenv("TAVILY_TEST_KEY", raising=False)
    with pytest.raises(ConfigError):
        TavilySearch("TAVILY_TEST_KEY")


async def test_search_reads_hits_and_credits(monkeypatch):
    monkeypatch.setenv("TAVILY_TEST_KEY", "k")
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "results": [{"url": "https://a.example.gov/x", "title": "A", "content": "c"}],
                "usage": {"credits": 2},
            },
        )

    page = await TavilySearch("TAVILY_TEST_KEY", transport=httpx.MockTransport(handler)).search(
        "hitel", language="hu", jurisdiction="Hungary"
    )
    assert [h.url for h in page.hits] == ["https://a.example.gov/x"] and page.credits == 2
    assert sent[0]["query"] == "hitel" and sent[0]["language"] == "hu"

    failing = TavilySearch(
        "TAVILY_TEST_KEY", transport=httpx.MockTransport(lambda r: httpx.Response(503))
    )
    with pytest.raises(ProviderError) as error:
        await failing.search("x", language="en", jurisdiction=None)
    assert error.value.retryable


async def public(host: str, port: int, **_: Any) -> list[Any]:
    return [(None, None, None, None, ("93.184.216.34", port))]


async def test_fetch_never_requests_a_refused_redirect_hop():
    requested: list[str] = []
    policy = SourcePolicy(permitted_hosts=frozenset({"stats.example.gov"}))

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        requested.append(host)
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://bank.example.com/terms"})
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})

    fetch = SafeFetch(policy, transport=httpx.MockTransport(handler), resolver=public)

    page = await fetch.fetch("https://stats.example.gov/moved")

    assert requested == ["stats.example.gov", "stats.example.gov"]  # robots.txt, then the page
    assert page.status == 0
    assert page.redirect_chain == (
        "https://stats.example.gov/moved",
        "https://bank.example.com/terms",
    )

    ok = await fetch.fetch("https://stats.example.gov/page")
    assert ok.status == 200 and b"ok" in ok.body and ok.redirect_chain[-1].endswith("/page")


async def test_fetch_reports_http_status_and_size_limit():
    policy = SourcePolicy(permitted_hosts=frozenset({"stats.example.gov"}))
    missing = SafeFetch(
        policy, transport=httpx.MockTransport(lambda r: httpx.Response(404)), resolver=public
    )
    assert (await missing.fetch("https://stats.example.gov/x")).status == 404

    large = SafeFetch(
        policy,
        max_bytes=10,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 100)),
        resolver=public,
    )
    assert (await large.fetch("https://stats.example.gov/x")).status == 413


def test_brief_file_builds_the_brief_and_role_profiles(tmp_path: Path):
    config = Configuration(
        models={"cheap": profile(), "strong": profile(model="strong-offline")},
        agents={
            "researcher": "cheap",
            "extractor": "cheap",
            "verifier": "cheap",
            "analyst": "strong",
            "synthesis": "strong",
        },
    )
    path = tmp_path / "brief.yaml"
    path.write_text(
        Path("config/pipeline-brief.example.yaml")
        .read_text()
        .replace("permitted_hosts: []", "permitted_hosts: [Stats.Example.gov]")
        .replace("mode: full", "mode: retained_only")
        .replace("models: {}", "models: {writer: cheap}")
    )

    loaded = load_brief(path, config)

    assert loaded.brief.mode is Mode.RETAINED_ONLY
    assert loaded.brief.limits.max_usd == Decimal("3")
    assert loaded.brief.source_policy.permits("stats.example.gov")
    assert loaded.profile_names["assessor"] == "strong"
    assert loaded.profile_names["writer"] == "cheap"

    path.write_text(path.read_text().replace("models: {writer: cheap}", "models: {critic: x}"))
    with pytest.raises(ConfigError):
        load_brief(path, config)


def test_brief_takes_reviewed_permissions_from_a_project_file(tmp_path: Path):
    config = Configuration(models={"cheap": profile()}, agents=dict.fromkeys(ROLES_AGENTS, "cheap"))
    reviewed = tmp_path / "project.yaml"
    reviewed.write_text(
        "acquisition_permissions:\n"
        "- {domain: stats.example.gov, access: true, processing: true, passages: true,"
        " review_status: trusted, permission_basis: reviewed}\n"
        "- {domain: pending.example.gov, access: true, processing: true, passages: true,"
        " review_status: pending, permission_basis: reviewed}\n"
    )
    path = tmp_path / "brief.yaml"
    path.write_text(
        Path("config/pipeline-brief.example.yaml")
        .read_text()
        .replace("permitted_hosts: []", f"permissions_file: {reviewed}\n  permitted_hosts: []")
    )

    policy = load_brief(path, config).brief.source_policy

    assert [r.domain for r in policy.rules] == ["stats.example.gov"]
    assert not policy.permits("pending.example.gov")

    path.write_text(path.read_text().replace(str(reviewed), str(tmp_path / "missing.yaml")))
    with pytest.raises(ConfigError):
        load_brief(path, config)


def robots_site(robots: httpx.Response, seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.headers['host']}{request.url.path}")
        assert request.headers["user-agent"].startswith("AdaptiveResearchEngine/")
        if request.url.path == "/robots.txt":
            return robots
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://stats.example.gov/private/x"})
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})

    return httpx.MockTransport(handler)


async def test_fetch_respects_robots_txt_and_caches_it_per_origin():
    policy = SourcePolicy(permitted_hosts=frozenset({"stats.example.gov"}))
    seen: list[str] = []
    rules = httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
    fetch = SafeFetch(policy, transport=robots_site(rules, seen), resolver=public)

    ok = await fetch.fetch("https://stats.example.gov/page")
    blocked = await fetch.fetch("https://stats.example.gov/private/a")
    moved = await fetch.fetch("https://stats.example.gov/moved")  # redirect into /private/

    assert ok.status == 200 and ok.robots_requests == 1
    assert blocked.status == 0 and "disallows" in blocked.blocked and blocked.robots_requests == 0
    assert moved.blocked and moved.redirect_chain[-1].endswith("/private/x")
    assert seen == [
        "stats.example.gov/robots.txt",
        "stats.example.gov/page",
        "stats.example.gov/moved",
    ]  # one robots.txt; refused paths never requested


async def test_missing_robots_allows_and_unreachable_robots_is_retryable():
    policy = SourcePolicy(permitted_hosts=frozenset({"stats.example.gov"}))
    seen: list[str] = []
    missing = SafeFetch(policy, transport=robots_site(httpx.Response(404), seen), resolver=public)
    assert (await missing.fetch("https://stats.example.gov/private/a")).status == 200

    down = SafeFetch(policy, transport=robots_site(httpx.Response(503), []), resolver=public)
    with pytest.raises(ProviderError) as raised:
        await down.fetch("https://stats.example.gov/page")
    assert raised.value.retryable and down.robots == {}  # not cached: retried next time
