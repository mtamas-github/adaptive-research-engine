"""Discovery outcomes: readable content, search attribution, criterion allocation,
temporary cooling, the discovery summary and the continuation planner.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pipeline_fakes import FakeWeb, Page, ScriptedModel, gap_refs, html, open_gap
from pipeline_harness import PHASE_3, handlers
from pydantic import BaseModel
from sqlalchemy import func, select
from test_open_web_policy import open_web
from test_stages import stage

from research_engine.db.models import AcquisitionDocument, AuditEvent
from research_engine.pipeline.brief import Brief, Criterion, Limits, SourcePolicy
from research_engine.pipeline.caller import canonical
from research_engine.pipeline.discovery import Query, order_queries, search
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import CriterionStatus
from research_engine.pipeline.outcomes import (
    COOL_ROUNDS,
    Attempt,
    DocumentRecord,
    History,
    SearchRecord,
    classify,
    cooling,
    failed_urls,
    fit,
    load,
    site_of,
)
from research_engine.pipeline.retain import retain
from research_engine.pipeline.schemas import (
    CriterionAssessment,
    GapReport,
    PlannedQuery,
    ResearchPlan,
    RoundAssessment,
)

INTEGRATION = PHASE_3[0]  # needs the disposable test database
T0 = datetime(2026, 12, 1, tzinfo=UTC)
RUN = uuid.uuid4()
LATER = uuid.uuid4()


def q(text: str, *ids: str, language: str = "en") -> Query:
    return Query(text, language, ids)


def brief_of(n: int) -> Brief:
    return Brief(
        project_id=uuid.uuid4(),
        question="?",
        criteria=tuple(Criterion(f"c{i}", f"criterion {i}") for i in range(1, n + 1)),
        required_languages=("en",),
        jurisdiction=None,
        source_policy=SourcePolicy(permitted_hosts=frozenset({"a.example"})),
        limits=Limits(max_usd=1, max_active_seconds=60),
    )


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


# --------------------------------------------------------------------------- pure rules


def test_fetch_outcomes_are_classified_without_conflating_kinds():
    assert classify(200, None) == "ok"
    assert classify(403, None) == "access" and classify(401, None) == "access"
    assert classify(404, None) == "not_found" and classify(410, None) == "not_found"
    assert classify(429, None) == "rate_limited"
    assert classify(503, None) == "transient" and classify(None, "timed out") == "transient"
    assert classify(200, None, blocked="robots.txt disallows") == "robots"
    assert site_of("site:www.Example.org/policies ads") == "example.org"
    assert site_of("example.org ads") is None


def test_a_multi_criterion_query_is_placed_by_its_most_open_criterion():
    brief = brief_of(3)
    states = {"c1": CriterionStatus.PARTIAL, "c2": CriterionStatus.PARTIAL}
    shared = q("shared", "c1", "c3")  # c3 is unanswered: the query serves it first
    ordered = order_queries(brief, [q("c2 only", "c2"), shared], states)
    assert ordered[0] is shared


def test_slots_rotate_to_the_least_searched_criteria_across_rounds():
    brief = brief_of(8)
    states = dict.fromkeys((f"c{i}" for i in range(1, 9)), CriterionStatus.PARTIAL)
    proposals = [q(f"{c}-{n}", c) for c in states for n in (1, 2, 3)]
    spent: dict[str, int] = {}
    served: list[str] = []
    for _ in range(3):  # three rounds of five slots
        chosen = order_queries(brief, proposals, states, spent)[:5]
        for query in chosen:
            proposals.remove(query)
            spent[query.criterion_ids[0]] = spent.get(query.criterion_ids[0], 0) + 1
            served.append(query.criterion_ids[0])
    assert set(served[:8]) == set(states)  # every criterion within the first 8 slots
    assert max(spent.values()) - min(spent.values()) <= 1


def test_allocation_follows_need_rather_than_equal_shares():
    brief = brief_of(3)
    states = {
        "c1": CriterionStatus.ANSWERED,
        "c2": CriterionStatus.UNANSWERED,
        "c3": CriterionStatus.PARTIAL,
    }
    ordered = order_queries(
        brief, [q("c1-a", "c1"), q("c3-a", "c3"), q("c2-a", "c2"), q("c2-b", "c2")], states
    )
    assert [x.text for x in ordered][:3] == ["c2-a", "c3-a", "c1-a"]
    # Only proposals count: a criterion nobody proposed for gets nothing.
    only = order_queries(brief, [q("c2-a", "c2"), q("c2-b", "c2")], states, {"c2": 9})
    assert [x.text for x in only] == ["c2-a", "c2-b"]


def history(*attempts: Attempt, rounds: int = 0, documents=(), searches=()) -> History:
    value = History(attempts=list(attempts), documents=list(documents), searches=list(searches))
    value.rounds[RUN] = [at(100 + i) for i in range(rounds)]
    return value


def fetch(url: str, kind: str, minute: int = 1, run_id: uuid.UUID = RUN) -> Attempt:
    return Attempt(url, url.split("/")[2], run_id, kind, at(minute))


def test_two_access_refusals_cool_a_site_temporarily_and_only_in_that_run():
    refused = history(
        fetch("https://gov.example/a", "access"), fetch("https://gov.example/b", "access")
    )
    assert "gov.example" in cooling(refused, RUN)
    assert "2 access" in cooling(refused, RUN)["gov.example"]
    assert cooling(refused, LATER) == {}  # a later run starts clear
    refused.rounds[RUN] = [at(100 + i) for i in range(COOL_ROUNDS)]
    assert cooling(refused, RUN) == {}  # it lapses after COOL_ROUNDS rounds


def test_transient_errors_never_cool_and_readable_documents_prevent_cooling():
    transient = history(*(fetch(f"https://busy.example/{i}", "transient") for i in range(5)))
    assert cooling(transient, RUN) == {}
    good = DocumentRecord("https://gov.example/ok", "gov.example", RUN, 900, 0, 1, None)
    mixed = history(
        fetch("https://gov.example/a", "access"),
        fetch("https://gov.example/b", "access"),
        documents=[good],
    )
    assert cooling(mixed, RUN) == {}


def test_unproductive_site_searches_cool_the_approach_not_the_publisher():
    searches = [
        SearchRecord(f"s{i}", f"site:pub.example ads {i}", "en", ("c1",), 10, RUN, at(i), {})
        for i in range(2)
    ]
    value = history(searches=searches)
    assert "site: searches" in cooling(value, RUN)["pub.example"]
    found = DocumentRecord("https://pub.example/kit", "pub.example", RUN, 500, 0, 0, "s1")
    assert cooling(history(searches=searches, documents=[found]), RUN) == {}


def test_within_a_run_final_failures_are_not_retried_and_recoverable_ones_twice():
    value = history(
        fetch("https://a.example/x", "access"),
        fetch("https://a.example/empty", "unreadable"),
        fetch("https://b.example/slow", "transient"),
        fetch("https://c.example/busy", "rate_limited"),
        fetch("https://c.example/busy", "rate_limited"),
    )
    assert failed_urls(value, RUN) == {
        "https://a.example/x",
        "https://a.example/empty",
        "https://c.example/busy",
    }
    assert failed_urls(value, LATER) == set()


def test_the_summary_is_shrunk_not_dropped_and_keeps_what_matters():
    discovery: dict[str, Any] = {
        "open_web": True,
        "source_scope": "open web",
        "reviewed_publishers": [f"p{i}.example" for i in range(30)],
        "searches": [
            {"query": f"old query {i} " + "x" * 80, "earlier_run": True} for i in range(40)
        ]
        + [{"query": f"new query {i} " + "y" * 80} for i in range(30)],
        "sites": [{"site": f"s{i}.example", "fetches": 1} for i in range(20)]
        + [{"site": "cool.example", "cooling": "site cooling: 2 access"}],
    }
    shrunk = fit(discovery, 3_000)
    assert len(canonical({"discovery": shrunk})) <= 3_000
    assert shrunk["open_web"] is True and shrunk["omitted"]["searches"] > 0
    assert not any(s.get("earlier_run") for s in shrunk["searches"])
    assert shrunk["searches"][-1]["query"].startswith("new query 29")
    assert any(s.get("cooling") for s in shrunk["sites"])
    assert fit(discovery, 10**6) == discovery  # nothing omitted when it fits


def test_site_statistics_give_way_before_this_runs_searches():
    """Phase E: 97 sites filled the summary while every search was omitted. Sites
    beyond ten (cooling ones kept) and unreachable originals go before searches."""
    discovery: dict[str, Any] = {
        "open_web": True,
        "searches": [{"query": f"query {i} " + "q" * 60} for i in range(30)],
        "sites": [{"site": f"site{i}.example", "fetches": 1, "readable": 1} for i in range(97)]
        + [{"site": "cool.example", "cooling": "site cooling: 2 access"}],
        "unreachable": [{"url": f"https://gone{i}.example/x"} for i in range(40)],
    }
    shrunk = fit(discovery, 4_500)
    assert len(canonical({"discovery": shrunk})) <= 4_500
    assert len(shrunk["searches"]) == 30 and "searches" not in shrunk["omitted"]
    assert len(shrunk["sites"]) < 20 and any(s.get("cooling") for s in shrunk["sites"])
    tighter = fit(discovery, 3_000)
    assert len(tighter["sites"]) == 10 and len(tighter["unreachable"]) == 10
    assert tighter["omitted"]["searches"] > 0  # searches go only after both are shed


# --------------------------------------------------------------------------- recorded runs

EMPTY = Page("<html><head><title>App</title><script>render()</script></head><body></body></html>")


@INTEGRATION
async def test_an_empty_page_is_not_retained_and_is_not_fetched_again_in_the_run(harness):
    url, short = "https://newsite.example.org/app", "https://newsite.example.org/price"
    web = FakeWeb(
        pages={url: EMPTY, short: html("Price", "Plan: $5 a month [c1].")},
        results_by_term={"pricing": [url, short]},
    )
    s = await stage(harness, web, brief=replace(harness.brief(), source_policy=open_web()))
    first = await retain(s, await search(s, [q("pricing", "c1")]))
    assert first.outcomes[url].status == "failed" and not first.outcomes[url].recoverable
    assert "no readable text" in first.outcomes[url].reason
    assert first.outcomes[short].status == "retained"  # short readable text is kept
    assert await s.corpus.retained_urls(s.brief.project_id) == {short}
    again = await search(s, [q("pricing again", "c1")])
    assert url not in {c.url for c in again}  # not retried in this run
    value = await load(harness.database, s.brief.project_id)
    assert [a.kind for a in value.attempts if a.url == url] == ["unreadable"]
    summary = await Knowledge(harness.database).discovery(s.brief, s.run.run_id)
    site = next(r for r in summary["sites"] if r["site"] == "newsite.example.org")
    assert site["unreadable"] == 1 and site["short_documents"] == 1
    assert summary["unreadable_documents"] == 1 and summary["documents_retained"] == 1


@INTEGRATION
async def test_a_historical_empty_version_no_longer_blocks_acquisition(harness):
    from research_engine.pipeline.policy import decide

    s = await stage(harness, brief=replace(harness.brief(), source_policy=open_web()))
    url = "https://newsite.example.org/app"
    rule = decide(s.brief.source_policy, url).rule
    assert rule is not None
    await s.corpus.retain(s.run, url, "App", b"<html></html>", "", rule)  # as before the check
    async with harness.database.transaction() as session:
        versions = await session.scalar(
            select(func.count()).where(AcquisitionDocument.project_id == s.brief.project_id)
        )
    assert versions == 1  # the historical record stays
    assert url not in await s.corpus.retained_urls(s.brief.project_id)
    value = await load(harness.database, s.brief.project_id)
    assert value.documents[0].readable_chars == 0


@INTEGRATION
async def test_a_document_is_credited_to_the_search_that_fetched_it(harness):
    page = "https://newsite.example.org/kit"
    web = FakeWeb(pages={page: html("Kit", "Rates [c1].")}, results_by_term={"kit": [page]})
    s = await stage(harness, web, brief=replace(harness.brief(), source_policy=open_web()))
    await retain(s, await search(s, [q("media kit", "c1")]))
    await retain(s, await search(s, [q("rate kit", "c1", "c2")]))
    entries = {
        e["query"]: e
        for e in (await Knowledge(harness.database).discovery(s.brief, s.run.run_id))["searches"]
    }
    assert entries["media kit"]["new_documents"] == 1 and entries["media kit"]["criteria"] == ["c1"]
    assert "new_documents" not in entries["rate kit"] or entries["rate kit"]["new_documents"] == 0
    assert entries["rate kit"]["already_known"] == 1
    assert entries["rate kit"]["criteria"] == ["c1", "c2"]
    async with harness.database.transaction() as session:
        events = await session.scalar(
            select(func.count()).where(
                AuditEvent.project_id == s.brief.project_id, AuditEvent.event == "search_outcome"
            )
        )
    assert events == 2


# --------------------------------------------------------------------------- scenario

REFUSED = [f"https://gov.example/page{i}" for i in range(8)]
BLANK = "https://blank.example/app"


def good(cid: str, k: int) -> str:
    return f"https://pub{cid}.example/r{k}"


def scenario_web() -> FakeWeb:
    pages: dict[str, Page] = {url: Page("Forbidden", status=403) for url in REFUSED}
    pages[BLANK] = EMPTY
    terms: dict[str, list[str]] = {"site:gov.example": REFUSED}
    for cid in ("c1", "c2", "c3"):  # c4 has no source anywhere: it stays open
        for k in range(1, 9):
            pages[good(cid, k)] = html(f"{cid} {k}", f"Programme {cid} detail {k} [{cid}].")
            terms[f"{cid} programme directory v{k}"] = [good(cid, k)]
    terms["c2 programme directory v1"].insert(0, BLANK)
    return FakeWeb(pages=pages, results_by_term=terms)


def scenario_assessor(requests: list[dict[str, Any]]):
    """Partial with evidence, unanswered without; one gap per criterion, continued."""

    def handler(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        rows = []
        for criterion in request["criteria"]:
            cid = criterion["id"]
            refs = [e["ref"] for e in request.get("evidence", []) if cid in e["criterion_ids"]]
            rows.append(
                CriterionAssessment(
                    criterion_id=cid,
                    state="partial" if refs else "unanswered",
                    answer="Some fixture evidence" if refs else "Nothing yet",
                    evidence_refs=refs,
                    gaps=[
                        GapReport(
                            text=f"{cid} terms not established", continues=open_gap(request, cid)
                        )
                    ],
                )
            )
        return RoundAssessment(criteria=rows)

    return handler


def scenario_planner(requests: list[dict[str, Any]]):
    """Each planning proposes, per gap to plan now, a reworded site: search for the
    same refusing site and a broad one; the first also a plain site search."""

    def handler(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        k = len(requests)
        queries = []
        for gap in request["gaps"]:
            if not gap["plan_now"]:
                continue
            cid, ref = gap["criterion_id"], [gap["ref"]]
            queries += [
                PlannedQuery(
                    text=f"site:gov.example {cid} rules wording {k}",
                    language="en",
                    criterion_ids=[cid],
                    gap_refs=ref,
                ),
                PlannedQuery(
                    text=f"{cid} programme directory v{k}",
                    language="en",
                    criterion_ids=[cid],
                    gap_refs=ref,
                ),
            ]
        if k == 1:
            queries.insert(
                0,
                PlannedQuery(
                    text="site:gov.example rules",
                    language="en",
                    criterion_ids=["c1"],
                    gap_refs=gap_refs(request, "c1"),
                ),
            )
        return ResearchPlan(queries=queries)

    return handler


@INTEGRATION
async def test_discovery_adapts_across_rounds_and_a_continuation_builds_on_it(harness):
    criteria = tuple(f"criterion {i}" for i in range(1, 5))
    brief = replace(
        harness.brief(criteria=criteria, max_rounds=4, queries_per_round=2),
        required_languages=("en",),
        source_policy=open_web(),
    )
    planner_requests: list[dict[str, Any]] = []
    web = scenario_web()
    model = ScriptedModel(
        handlers(planner=scenario_planner(planner_requests), assessor=scenario_assessor([]))
    )
    outcome = await run(brief, harness.deps(model, web))

    gov = [text for text, _ in web.searches if "site:gov.example" in text]
    # Site searches of gov.example are refused twice; then the site cools.
    assert len(gov) == 2, web.searches
    assert all(web.fetches.count(url) <= 1 for url in REFUSED)  # never retried in the run
    assert sum(url in REFUSED for url in web.fetches) == 6
    assert web.fetches.count(BLANK) == 1
    served = {text.split()[0] for text, _ in web.searches if "programme directory" in text}
    assert served == {"c1", "c2", "c3", "c4"}  # no criterion starved with 2 slots a round
    assert (
        "discovery" not in planner_requests[0].get("background", {})
        or not (planner_requests[0]["background"]["discovery"]["searches"])
    )  # nothing searched yet
    later = [r for r in planner_requests[1:] if r.get("background", {}).get("discovery")]
    assert later, "the planner was not asked again with the discovery summary"
    # The summary as it stands at the end of the run (what the next planning sees).
    last = await Knowledge(harness.database).discovery(brief, outcome.run_id)
    gov_site = next(r for r in last["sites"] if r["site"] == "gov.example")
    assert gov_site["access"] >= 2 and "cooling" in gov_site
    assert any(e.get("new_documents") for e in last["searches"])
    assert last["open_web"] is True and last["unreadable_documents"] == 1
    assert outcome.verified_links > 0

    # A continuation run in the same project: the plan and the discovery history
    # carry over, so the planner starts from what is known.
    second: list[dict[str, Any]] = []
    web2 = scenario_web()
    model2 = ScriptedModel(
        handlers(planner=scenario_planner(second), assessor=scenario_assessor([]))
    )
    await run(brief, harness.deps(model2, web2))
    if second:
        first = second[0]
        assert {g["criterion_id"] for g in first["gaps"]} == {"c1", "c2", "c3", "c4"}
        earlier = first["background"]["discovery"]
        # Earlier searches are listed once, under the gaps and the criteria.
        listed = [s for g in first["gaps"] for a in g["approaches"] for s in a["searches"]]
        listed += [s for c in first["criteria"] for s in c.get("searched", [])]
        assert any("site:gov.example" in s for s in listed)
        assert earlier["earlier_searches_listed_elsewhere"] and not earlier["searches"]
        gov_history = next(r for r in earlier["sites"] if r["site"] == "gov.example")
        assert gov_history["access"] >= 2 and "cooling" not in gov_history  # visible, not active
    # An identical search is never sent twice in the project.
    assert not set(web.searches) & set(web2.searches)
    assert "site:gov.example rules" not in [t for t, _ in web2.searches]
    # The background always fits the room the planner's context leaves.
    from research_engine.pipeline.plan import background

    s = await stage(harness, brief=brief)
    tight = await background(s, 1_800)
    assert len(canonical({"background": tight})) <= 1_800
    # The essentials are never dropped: pending work and the source permissions.
    tiny = await background(s, 200)
    assert tiny["pending"] and tiny["discovery"]["open_web"] is True
    assert tiny["discovery"]["statistics"] == "omitted: no room in this request"


@INTEGRATION
async def test_discovery_survives_planner_context_pressure(harness):
    pages = {f"https://n{i}.example/p": html(f"P{i}", f"Fact {i} [c1].") for i in range(12)}
    terms = {f"topic {i}": [f"https://n{i}.example/p"] for i in range(12)}
    web = FakeWeb(pages=pages, results_by_term=terms)
    requests: list[dict[str, Any]] = []

    def planner(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        k = len(requests)
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"topic {2 * k + j} " + "padding words " * 20,
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"]
                for j in range(2)
            ]
        )

    def assessor(request: dict[str, Any]) -> BaseModel:
        refs = [e["ref"] for e in request.get("evidence", [])]
        return RoundAssessment(
            criteria=[
                CriterionAssessment(
                    criterion_id=c["id"],
                    state="partial",
                    answer="Some",
                    evidence_refs=refs if c["id"] == "c1" else [],
                    gaps=[GapReport(text="more", continues=open_gap(request, c["id"]))],
                )
                for c in request["criteria"]
            ]
        )

    brief = replace(
        harness.brief(max_rounds=4, queries_per_round=2),
        required_languages=("en",),
        source_policy=open_web(),
    )
    limit = 9_000
    model = ScriptedModel(handlers(planner=planner, assessor=assessor))
    deps = harness.deps(model, web, profiles={"planner": {"max_context_chars": limit}})
    await run(brief, deps)
    late = requests[-1]
    assert len(requests) >= 2
    assert len(canonical(late)) <= limit
    assert late["gaps"]  # the gaps are never squeezed out by the summary
    assert "background" in late and late["background"]["discovery"]["searches"]


@INTEGRATION
async def test_the_planner_context_keeps_its_mandatory_parts_and_reserves_history(harness):
    """Observed live: with a long history the first planning of a new execution
    dropped its whole background (source scope, permissions, pending work) while
    every gap listed its full search history. Mandatory parts always stay; the
    history is bounded within its share and counted where it was cut; earlier
    searches are listed once; site statistics take what is left."""
    pages = {f"https://n{i}.example/p": html(f"P{i}", f"Fact {i} [c1].") for i in range(30)}
    terms = {f"topic {i}": [f"https://n{i}.example/p"] for i in range(30)}
    requests: list[dict[str, Any]] = []

    def planner(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        k = len(requests)
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"topic {3 * k + j} " + "padding words " * 12,
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"]
                for j in range(3)
            ]
        )

    def assessor(request: dict[str, Any]) -> BaseModel:
        return RoundAssessment(
            criteria=[
                CriterionAssessment(
                    criterion_id=c["id"],
                    state="partial",
                    answer="Some",
                    evidence_refs=[],
                    gaps=[GapReport(text="more", continues=open_gap(request, c["id"]))],
                )
                for c in request["criteria"]
            ]
        )

    brief = replace(
        harness.brief(max_rounds=4, queries_per_round=3),
        required_languages=("en",),
        source_policy=open_web(),
    )
    model = ScriptedModel(handlers(planner=planner, assessor=assessor))
    await run(brief, harness.deps(model, FakeWeb(pages=pages, results_by_term=terms)))
    earlier = len(requests)

    limit = 6_000
    tight = harness.deps(
        ScriptedModel(handlers(planner=planner, assessor=assessor)),
        FakeWeb(pages=pages, results_by_term=terms),
        profiles={"planner": {"max_context_chars": limit}},
    )
    await run(replace(brief, limits=replace(brief.limits, max_rounds=1)), tight)
    first = requests[earlier]
    assert len(canonical(first)) <= limit
    # Mandatory: question, criteria, scope, actions, gaps, pending work, permissions.
    assert first["question"] == brief.question
    assert [c["id"] for c in first["criteria"]] == [c.criterion_id for c in brief.criteria]
    assert first["required_languages"] == ["en"] and first["execution"]["available_actions"]
    assert {g["criterion_id"] for g in first["gaps"]} == {"c1", "c2"}
    background = first["background"]
    assert set(background["pending"]) == {
        "selected_links",
        "passages_not_extracted",
        "evidence_not_verified",
    }
    assert background["discovery"]["open_web"] is True and background["discovery"]["source_scope"]
    # Earlier searches are listed once, under the gaps (bounded, with what was cut
    # counted), not again in the discovery summary.
    shown = [s for g in first["gaps"] for a in g["approaches"] for s in a["searches"]]
    assert shown and all(len(a["searches"]) <= 3 for g in first["gaps"] for a in g["approaches"])
    assert any(a.get("searches_omitted") for g in first["gaps"] for a in g["approaches"])
    assert not background["discovery"].get("searches")
    assert background["discovery"]["earlier_searches_listed_elsewhere"] >= len(shown)


def _no_plan() -> BaseModel:
    from research_engine.pipeline.schemas import ResearchPlan

    return ResearchPlan(queries=[])


@INTEGRATION
async def test_earlier_searches_reach_the_planner_when_their_gap_was_restated(harness):
    """Phase E: searches of earlier executions were dropped from the planner's context
    (the discovery summary sheds them first, and a gap the assessor restated without
    naming it has no approaches). They are listed under their criterion instead."""
    pages = {f"https://n{i}.example/p": html(f"P{i}", f"Fact {i} [c1].") for i in range(6)}
    web = FakeWeb(
        pages=pages, results_by_term={f"angle {i}": [f"https://n{i}.example/p"] for i in range(6)}
    )
    requests: list[dict[str, Any]] = []

    def planner(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        k = len(requests)
        return ResearchPlan(
            queries=[
                PlannedQuery(
                    text=f"angle {k} " + "padding words " * 15,
                    language="en",
                    criterion_ids=[g["criterion_id"]],
                    gap_refs=[g["ref"]],
                )
                for g in request["gaps"]
                if g["plan_now"] and g["criterion_id"] == "c1"
            ]
        )

    def assessor(request: dict[str, Any]) -> BaseModel:
        n = len([r for r in requests])
        return RoundAssessment(
            criteria=[
                CriterionAssessment(
                    criterion_id=c["id"],
                    state="partial",
                    answer="Some",
                    evidence_refs=[],
                    # Restated in new words each time, without "continues".
                    gaps=[GapReport(text=f"still missing, take {n}")],
                )
                for c in request["criteria"]
            ]
        )

    brief = replace(
        harness.brief(max_rounds=2, queries_per_round=2),
        required_languages=("en",),
        source_policy=open_web(),
    )
    model = ScriptedModel(handlers(planner=planner, assessor=assessor))
    await run(brief, harness.deps(model, web))
    first_run = [text for text, _ in web.searches if text.startswith("angle")]
    assert first_run
    count = len(requests)
    # A later execution with a tight planner context.
    limit = 9_000
    deps = harness.deps(model, web, profiles={"planner": {"max_context_chars": limit}})
    await run(brief, deps)
    later = requests[count]
    assert len(canonical(later)) <= limit
    c1 = next(c for c in later["criteria"] if c["id"] == "c1")
    gap = next(g for g in later["gaps"] if g["criterion_id"] == "c1")
    assert not gap["approaches"]  # the restated gap has none of its own
    listed = " ".join(c1.get("searched", []))
    assert any(text.strip() in listed for text in first_run[-1:])
    assert all(
        line.endswith(("new documents", "evidence")) or ":" in line for line in c1["searched"]
    )
