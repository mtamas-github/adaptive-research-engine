"""Search approaches (code-owned gap identities, no model labels), stopping that
never mistakes exhausted research for sufficient coverage, unreachable originals,
challenge pages and the dispatch wording.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pipeline_fakes import FakeWeb, Page, ScriptedModel, html, open_gap
from pipeline_harness import PHASE_3, handlers
from pydantic import BaseModel
from test_discovery_outcomes import brief_of
from test_open_web_policy import open_web
from test_stages import stage

from research_engine.pipeline.approaches import approach, attempts, of_record, states
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.discovery import Query, search
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import (
    CriterionState,
    CriterionStatus,
    Mode,
    ReportKind,
    RunOutcome,
    StopReason,
    from_json,
    to_json,
)
from research_engine.pipeline.outcomes import (
    Attempt,
    DocumentRecord,
    History,
    SearchRecord,
    unreachable,
)
from research_engine.pipeline.retain import challenge_phrase, retain
from research_engine.pipeline.schemas import (
    CriterionAssessment,
    GapReport,
    PlannedQuery,
    ResearchPlan,
    RoundAssessment,
)

INTEGRATION = PHASE_3[0]
RUN = uuid.uuid4()
T0 = datetime(2026, 12, 1, tzinfo=UTC)
BRIEF = brief_of(3)
KEY = {c.criterion_id: criterion_key(c) for c in BRIEF.criteria}


def at(minute: int) -> datetime:
    return T0 + timedelta(minutes=minute)


def searched(
    n: int, text: str, *ids: str, gaps: tuple[str, ...] = (), language: str = "en"
) -> SearchRecord:
    return SearchRecord(
        identity=f"s{n}",
        query=text,
        language=language,
        criterion_ids=ids,
        hits=3,
        run_id=RUN,
        at=at(n),
        outcome={"selected": []},
        gap_ids=gaps,
    )


def found(n: int, *keys: str, pending: bool = False) -> DocumentRecord:
    return DocumentRecord(
        url=f"https://p{n}.example/x",
        host=f"p{n}.example",
        run_id=RUN,
        readable_chars=900,
        withheld=0,
        evidence=len(keys),
        found_by=f"s{n}",
        evidence_keys=keys,
        pending=pending,
    )


def history(searches, documents=(), rounds: int = 0, attempts=()) -> History:
    value = History(searches=list(searches), documents=list(documents), attempts=list(attempts))
    value.rounds[RUN] = [at(100 + i) for i in range(rounds)]
    return value


# --------------------------------------------------------------------------- approaches


def test_searches_for_different_gaps_are_different_approaches_however_alike():
    same_words = "caregiver newsletter media kit rates"
    a = searched(1, same_words, "c1", gaps=("G-aaaa1111",))
    b = searched(2, same_words, "c1", gaps=("G-bbbb2222",))
    reworded = searched(3, "newsletter sponsorship prices", "c1", gaps=("G-aaaa1111",))
    site = searched(4, f"site:x.org {same_words}", "c1", gaps=("G-aaaa1111",))
    spanish = searched(5, same_words, "c1", gaps=("G-aaaa1111",), language="es")
    keys = {r.identity: of_record(BRIEF, r) for r in (a, b, reworded, site, spanish)}
    assert keys["s1"] != keys["s2"]  # genuinely different purposes are never grouped
    assert keys["s1"] == keys["s3"]  # rewording does not make a new approach
    assert len({keys["s1"], keys["s4"], keys["s5"]}) == 3  # kind and language differ


def test_searches_recorded_without_gaps_group_by_their_criteria():
    old = searched(1, "platform ad policy", "c1")
    other = searched(2, "platform ad policy", "c2")
    assert of_record(BRIEF, old) == approach((), {KEY["c1"]}, "platform ad policy", "en")
    assert of_record(BRIEF, old) != of_record(BRIEF, other)


def test_progress_is_evidence_for_the_searchs_own_criteria():
    gap = ("G-aaaa1111",)
    searches = [
        searched(i, f"media kit audience rates wording {w}", "c1", gaps=gap)
        for i, w in ((1, "alpha"), (2, "beta"), (3, "gamma"))
    ]
    documents = [found(1, KEY["c2"]), found(2, KEY["c2"]), found(3, KEY["c2"])]
    value = history(searches, documents)
    assert set(states(value, BRIEF, RUN).values()) == {"exhausted"}
    [row] = attempts(value, BRIEF, RUN, gap[0])
    assert row["evidence"] == 3 and row["state"] == "exhausted" and len(row["searches"]) == 3


def test_repeatedly_productive_approaches_never_cool():
    searches = [
        searched(i, f"directory listing providers {w}", "c1", gaps=("G-aaaa1111",))
        for i, w in enumerate(("alpha", "beta", "gamma", "delta", "omega"), 1)
    ]
    documents = [found(i, KEY["c1"]) for i in range(1, 6)]
    assert set(states(history(searches, documents), BRIEF, RUN).values()) == {"active"}


def test_two_unproductive_cool_for_three_rounds_then_one_more_exhausts():
    gap = ("G-aaaa1111",)
    searches = [
        searched(1, "platform ad policy financial alpha", "c1", gaps=gap),
        searched(2, "platform ad policy financial beta", "c1", gaps=gap),
    ]
    value = history(searches, rounds=1)
    assert set(states(value, BRIEF, RUN).values()) == {"cooling"}
    value.rounds[RUN] = [at(100 + i) for i in range(3)]
    assert set(states(value, BRIEF, RUN).values()) == {"active"}  # cooling lapsed
    value.searches.append(searched(200, "platform ad policy financial gamma", "c1", gaps=gap))
    assert set(states(value, BRIEF, RUN).values()) == {"exhausted"}
    assert set(states(value, BRIEF, uuid.uuid4()).values()) == set()  # a later run: active


def test_documents_still_being_processed_leave_a_search_undecided():
    gap = ("G-aaaa1111",)
    searches = [
        searched(1, "partner programme apply alpha", "c1", gaps=gap),
        searched(2, "partner programme apply beta", "c1", gaps=gap),
    ]
    value = history(searches, [found(1, pending=True), found(2, pending=True)], rounds=1)
    assert set(states(value, BRIEF, RUN).values()) == {"active"}


# --------------------------------------------------------------------------- unreachable


def test_unreachable_is_exact_url_and_only_permanent_kinds():
    def attempt(url: str, kind: str, minute: int) -> Attempt:
        return Attempt(url, "h.example", RUN, kind, at(minute))

    value = history(
        [],
        attempts=[
            attempt("https://h.example/policy", "robots", 1),
            attempt("https://h.example/a", "access", 2),
            attempt("https://h.example/b", "transient", 3),
            attempt("https://h.example/c", "unreadable", 4),
            attempt("https://h.example/d", "not_found", 5),
            attempt("https://h.example/e", "access", 6),
            attempt("https://h.example/e", "ok", 7),  # later success clears it
        ],
    )
    gone = unreachable(value)
    assert set(gone) == {
        "https://h.example/policy",
        "https://h.example/a",
        "https://h.example/c",
        "https://h.example/d",
    }
    assert gone["https://h.example/policy"].kind == "robots"


# --------------------------------------------------------------------------- challenge pages

CLOUDFLARE = (
    "Just a moment... Checking your browser before accessing example.org. "
    "This process is automatic. Your browser will redirect shortly."
)
PERIMETER = (
    "Access to this page has been denied because we believe you are using "
    "automation tools to browse the website. Press & Hold to confirm you are a human."
)


@pytest.mark.parametrize(
    "text", [CLOUDFLARE, PERIMETER, "Verifying you are human. This may take a few seconds."]
)
def test_challenge_pages_are_recognised(text: str):
    assert challenge_phrase(text)


@pytest.mark.parametrize(
    "text",
    [
        "Just a moment: our pricing is $5 a month for families. Captcha-free sign up.",
        "Captcha",
        "We are checking your browser compatibility list. "
        + "Real article text. " * 200
        + "Checking your browser before accessing the portal is described above.",
        "Media kit: rates on request. Contact sales.",
    ],
)
def test_short_pages_with_generic_words_and_long_articles_are_kept(text: str):
    assert challenge_phrase(text) is None


@INTEGRATION
async def test_a_challenge_page_is_not_retained_and_is_recorded(harness):
    wall, page = "https://wall.example.org/a", "https://ok.example.org/b"
    web = FakeWeb(
        pages={wall: html("Just a moment...", CLOUDFLARE), page: html("Rates", "Plan: $5 [c1].")},
        results_by_term={"rates": [wall, page]},
    )
    s = await stage(harness, web, brief=replace(harness.brief(), source_policy=open_web()))
    result = await retain(s, await search(s, [Query("rates", "en", ("c1",))]))
    assert result.outcomes[wall].status == "failed" and not result.outcomes[wall].recoverable
    assert "access challenge page" in result.outcomes[wall].reason
    assert await s.corpus.retained_urls(s.brief.project_id) == {page}
    summary = await Knowledge(harness.database).discovery(s.brief, s.run.run_id)
    assert {"url": wall, "outcome": "unreadable"} in summary["unreachable"]


# --------------------------------------------------------------------------- outcome wording


def test_dispatch_summary_shows_the_model_and_search_split_and_old_records_load():
    outcome = RunOutcome(
        run_id=uuid.uuid4(),
        mode=Mode.FULL,
        stop=StopReason.SUFFICIENT,
        criteria={
            "c1": CriterionState("c1", CriterionStatus.ANSWERED, "a"),
            "c2": CriterionState(
                "c2",
                CriterionStatus.PARTIAL,
                "b",
                search_value="none",
                search_value_reason="not publicly documented",
            ),
        },
        report=ReportKind.NARRATIVE,
        report_markdown="",
        rounds=3,
        searches=105,
        fetches=1,
        documents=1,
        verified_links=1,
        dispatches=201,
        rejected_statements=0,
        unprocessed_passages=0,
        unverified_links=0,
        spend_usd=Decimal("1"),
        charged_exposure_usd=Decimal("0"),
        model_dispatches=96,
    )
    text = outcome.summary()
    assert "201 dispatches (96 model, 105 search)" in text
    assert "1 incomplete but exhausted" in text and "stopped: sufficient" in text
    assert from_json(to_json(outcome)) == outcome
    old = to_json(outcome)
    del old["model_dispatches"]
    for state in old["criteria"].values():
        del state["search_value"], state["search_value_reason"]
    assert from_json(old).criteria["c2"].search_value == "high"  # older records still load


# --------------------------------------------------------------------------- scenario

WALL = "https://policy.example.com/financial-ads"


def scenario_web() -> FakeWeb:
    pages: dict[str, Page] = {WALL: Page("Forbidden", status=403)}
    terms: dict[str, list[str]] = {}
    for k in range(1, 12):
        kit = f"https://kits{k}.example/kit"
        pages[kit] = html(f"Kit {k}", f"A caregiving page {k}, relevant only elsewhere [c2].")
        terms[f"family media kit audience rates wording{k}"] = [WALL, kit]
        good = f"https://employers{k}.example/programme"
        pages[good] = html(f"Programme {k}", f"Employer programme {k} has published terms [c2].")
        terms[f"employer programme terms batch{k}"] = [good]
    return FakeWeb(pages=pages, results_by_term=terms)


def scenario_assessor(request: dict[str, Any]) -> BaseModel:
    """c2 is answered once eight evidence items support it; c1 never gets evidence.
    The further search value always stays high: exhaustion is code's decision."""
    rows = []
    for criterion in request["criteria"]:
        cid = criterion["id"]
        refs = [e["ref"] for e in request.get("evidence", []) if cid in e["criterion_ids"]]
        answered = cid == "c2" and len(refs) >= 8
        rows.append(
            CriterionAssessment(
                criterion_id=cid,
                state="answered" if answered else ("partial" if refs else "unanswered"),
                answer="fixture" if refs else "nothing",
                evidence_refs=refs,
                gaps=[] if answered else [GapReport(text="more", continues=open_gap(request, cid))],
                further_search_value="none" if answered else "high",
            )
        )
    return RoundAssessment(criteria=rows)


def scenario_planner(requests: list[dict[str, Any]]):
    """Per gap to plan now: c1 gets a reworded media-kit search (same approach, never
    productive for c1); c2 gets a new employer-programme batch (productive)."""

    def handler(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        k = len(requests)
        queries = []
        for gap in request["gaps"]:
            if not gap["plan_now"]:
                continue
            cid = gap["criterion_id"]
            text = (
                f"family media kit audience rates wording{k}"
                if cid == "c1"
                else f"employer programme terms batch{k}"
            )
            queries.append(
                PlannedQuery(text=text, language="en", criterion_ids=[cid], gap_refs=[gap["ref"]])
            )
        return ResearchPlan(queries=queries)

    return handler


@INTEGRATION
async def test_unproductive_approaches_cool_productive_work_continues_and_nothing_is_sufficient(
    harness,
):
    brief = replace(
        harness.brief(max_rounds=10, queries_per_round=2),
        required_languages=("en",),
        source_policy=open_web(),
    )
    requests: list[dict[str, Any]] = []
    web = scenario_web()
    model = ScriptedModel(handlers(planner=scenario_planner(requests), assessor=scenario_assessor))
    outcome = await run(brief, harness.deps(model, web))

    kits = [t for t, _ in web.searches if "media kit" in t]
    programmes = [t for t, _ in web.searches if "employer programme" in t]
    assert 2 <= len(kits) <= 3, kits  # unproductive: cooled, then the gap is exhausted
    assert len(set(web.searches)) == len(web.searches)  # nothing repeated
    assert len(programmes) >= 3  # the productive approach never cooled
    assert outcome.criteria["c2"].status is CriterionStatus.ANSWERED
    # c1 is incomplete and its approaches are exhausted: that is never "sufficient".
    assert outcome.stop is StopReason.EXHAUSTED
    assert "## Outstanding research" in outcome.report_markdown
    assert "exhausted" in outcome.report_markdown.split("## Outstanding research")[1]
    assert web.fetches.count(WALL) == 1  # the refused original is not fetched again
    c1_rows = [
        row
        for r in requests
        for g in r["gaps"]
        if g["criterion_id"] == "c1"
        for row in g["approaches"]
    ]
    assert any(row["state"] in {"cooling", "exhausted"} for row in c1_rows)
    later = [r for r in requests if r.get("background", {}).get("discovery")]
    assert any(
        {"url": WALL, "outcome": "access"} in r["background"]["discovery"]["unreachable"]
        for r in later
    )

    # A later run in the same project: the refused URL stays unreachable (exact URL).
    web2 = scenario_web()
    model2 = ScriptedModel(handlers(planner=scenario_planner([]), assessor=scenario_assessor))
    await run(
        replace(brief, limits=replace(brief.limits, max_rounds=2)), harness.deps(model2, web2)
    )
    assert WALL not in web2.fetches


def none_assessor(request: dict[str, Any]) -> BaseModel:
    """Every criterion partial; no further search value from the second assessment."""
    none_assessor.calls += 1  # type: ignore[attr-defined]
    return RoundAssessment(
        criteria=[
            CriterionAssessment(
                criterion_id=c["id"],
                state="partial",
                answer="fixture",
                evidence_refs=[e["ref"] for e in request.get("evidence", [])][:1],
                gaps=[
                    GapReport(text="not publicly documented", continues=open_gap(request, c["id"]))
                ],
                further_search_value="low" if none_assessor.calls < 2 else "none",  # type: ignore[attr-defined]
                further_search_reason="not publicly documented",
            )
            for c in request["criteria"]
        ]
    )


WEB_PAGE = "https://a.example/x"


def one_page() -> FakeWeb:
    return FakeWeb(
        pages={WEB_PAGE: html("A", "Fact [c1] [c2].")}, results_by_language={"en": [WEB_PAGE]}
    )


@INTEGRATION
async def test_no_further_search_value_never_makes_partial_research_sufficient(harness):
    none_assessor.calls = 0  # type: ignore[attr-defined]
    brief = replace(
        harness.brief(max_rounds=6), required_languages=("en",), source_policy=open_web()
    )
    planned = ScriptedModel(
        handlers(
            planner=lambda r: ResearchPlan(
                queries=[
                    PlannedQuery(
                        text=f"nothing here {len(r['gaps'])}",
                        language="en",
                        criterion_ids=[g["criterion_id"]],
                        gap_refs=[g["ref"]],
                    )
                    for g in r["gaps"]
                    if g["plan_now"]
                ][:1]
            ),
            assessor=none_assessor,
        )
    )
    outcome = await run(brief, harness.deps(planned, one_page()))
    assert outcome.stop is StopReason.EXHAUSTED  # not SUFFICIENT
    assert all(c.exhausted for c in outcome.criteria.values())
    assert "2 incomplete but exhausted" in outcome.summary()
    assert "## Outstanding research" in outcome.report_markdown


def test_none_without_a_reason_counts_as_low():
    from research_engine.pipeline.assess import _search_value

    row = CriterionAssessment(
        criterion_id="c1",
        state="partial",
        answer="x",
        evidence_refs=[],
        gaps=[],
        further_search_value="none",
    )
    assert _search_value(row, CriterionStatus.PARTIAL) == "low"
    assert _search_value(row, CriterionStatus.ANSWERED) == "none"


def test_a_divided_gaps_parts_see_its_approaches_and_criteria_see_the_rest():
    from research_engine.pipeline.approaches import criterion_history

    parent, part = "G-aaaa1111", "G-bbbb2222"
    value = history(
        [
            searched(1, "media kit rates", "c1", gaps=(parent,)),
            searched(2, "old directory listing", "c1"),
            searched(3, "audience survey", "c2"),
        ]
    )
    [row] = attempts(value, BRIEF, RUN, part, [parent])
    assert row["searches"] == ["media kit rates"]
    listed = criterion_history(value, BRIEF, RUN, ["c1"], [part])
    assert [line.split(" [")[0] for line in listed["c1"]] == [
        "old directory listing",
        "media kit rates",
    ]
    # A search a shown gap's approaches already list is not repeated under its criterion.
    assert criterion_history(value, BRIEF, RUN, ["c1"], [parent]) == {"c1": [listed["c1"][0]]}
