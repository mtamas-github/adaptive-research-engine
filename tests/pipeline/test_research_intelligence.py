"""Group A: search intents, sufficiency, unreachable originals, challenge pages and
the dispatch wording.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pipeline_fakes import FakeWeb, Page, ScriptedModel, html
from pipeline_harness import PHASE_3, handlers
from pydantic import BaseModel
from test_discovery_outcomes import brief_of
from test_open_web_policy import open_web
from test_stages import stage

from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.discovery import Query, search
from research_engine.pipeline.intents import intent_entries, intent_id, resolve, states, tokens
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
from research_engine.pipeline.schemas import CriterionAssessment, PlannedQuery, RoundAssessment

INTEGRATION = PHASE_3[0]
RUN = uuid.uuid4()
T0 = datetime(2026, 12, 1, tzinfo=UTC)
BRIEF = brief_of(3)
KEY = {c.criterion_id: criterion_key(c) for c in BRIEF.criteria}


def at(minute: int) -> datetime:
    return T0 + timedelta(minutes=minute)


def searched(
    n: int, text: str, *ids: str, intent: str | None = None, language: str = "en"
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
        intent=intent,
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


# --------------------------------------------------------------------------- intents


def test_explicit_intent_ids_survive_and_explicit_intents_never_merge_lexically():
    first = searched(1, "caregiver newsletter media kit rates", "c1", intent="media kits")
    again = searched(
        2, "caregiver newsletter media kit rates 2", "c1", intent=intent_id("media kits")
    )
    other = searched(3, "caregiver newsletter media kit rates", "c1", intent="newsletter audience")
    intents = resolve(history([first, again, other]), BRIEF)
    assert intents.of_search["s1"] == intents.of_search["s2"] == intent_id("media kits")
    assert intents.of_search["s3"] == intent_id("newsletter audience")  # same words, own aim


def test_lexical_fallback_needs_shared_criteria_approach_and_language():
    base = searched(1, "employer caregiver benefit vendor partnership program", "c1")
    same = searched(2, "employer caregiver benefit vendor partnership programs apply", "c1")
    other_criterion = searched(3, "employer caregiver benefit vendor partnership program", "c2")
    restricted = searched(4, "site:shrm.org employer caregiver benefit vendor partnership", "c1")
    spanish = searched(
        5, "employer caregiver benefit vendor partnership program", "c1", language="es"
    )
    unrelated = searched(6, "podcast sponsorship rates for caregivers", "c1")
    intents = resolve(history([base, same, other_criterion, restricted, spanish, unrelated]), BRIEF)
    ids = intents.of_search
    assert ids["s1"] == ids["s2"]
    assert len({ids["s1"], ids["s3"], ids["s4"], ids["s5"], ids["s6"]}) == 5


def test_progress_is_evidence_for_the_intents_own_criteria():
    # Evidence for another criterion is not progress towards this intent.
    searches = [
        searched(i, f"media kit audience rates wording {w}", "c1")
        for i, w in ((1, "alpha"), (2, "beta"), (3, "gamma"))
    ]
    documents = [found(1, KEY["c2"]), found(2, KEY["c2"]), found(3, KEY["c2"])]
    value = history(searches, documents, rounds=0)
    intents = resolve(value, BRIEF)
    entry = intent_entries(value, BRIEF, RUN)[0]
    assert len(intents.by_id) == 1
    assert entry["evidence"] == 3 and entry["progress"] == 0
    assert entry["state"] == "exhausted" and entry["unproductive_streak"] == 3


def test_repeatedly_productive_intents_never_cool():
    searches = [
        searched(i, f"directory listing providers {w}", "c1")
        for i, w in enumerate(("alpha", "beta", "gamma", "delta", "omega"), 1)
    ]
    documents = [found(i, KEY["c1"]) for i in range(1, 6)]
    value = history(searches, documents)
    assert set(states(value, resolve(value, BRIEF), RUN).values()) == {"active"}


def test_two_unproductive_cool_for_three_rounds_then_one_more_exhausts():
    searches = [
        searched(1, "platform ad policy financial alpha", "c1"),
        searched(2, "platform ad policy financial beta", "c1"),
    ]
    value = history(searches, rounds=1)
    intents = resolve(value, BRIEF)
    assert set(states(value, intents, RUN).values()) == {"cooling"}
    value.rounds[RUN] = [at(100 + i) for i in range(3)]
    assert set(states(value, intents, RUN).values()) == {"active"}  # cooling lapsed
    value.searches.append(searched(200, "platform ad policy financial gamma", "c1"))
    assert set(states(value, resolve(value, BRIEF), RUN).values()) == {"exhausted"}
    # A later run starts active; the history stays visible.
    assert set(states(value, resolve(value, BRIEF), uuid.uuid4()).values()) == {"active"}


def test_documents_still_being_processed_leave_a_search_undecided():
    searches = [
        searched(1, "partner programme apply alpha", "c1"),
        searched(2, "partner programme apply beta", "c1"),
    ]
    value = history(searches, [found(1, pending=True), found(2, pending=True)], rounds=1)
    assert set(states(value, resolve(value, BRIEF), RUN).values()) == {"active"}


def test_tokens_drop_common_words_years_and_the_site_operator():
    assert tokens("site:x.org The official 2026 media kit for caregivers") == {
        "media",
        "kit",
        "caregivers",
    }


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


def scenario_assessor(requests: list[dict[str, Any]]):
    """c1: reworded, undeclared media-kit searches that find nothing for c1; once its
    intent is exhausted the assessor gives it no further search value. c2: a declared
    intent that keeps producing evidence until answered."""

    def handler(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        k = len(requests)
        intents = request.get("discovery", {}).get("intents", [])
        c1_done = any(i["state"] == "exhausted" and "c1" in i["criteria"] for i in intents)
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
                    gaps=[] if answered else ["more"],
                    next_queries=[]
                    if answered
                    else [
                        PlannedQuery(
                            text=f"family media kit audience rates wording{k}",
                            language="en",
                            criterion_ids=["c1"],
                        )
                        if cid == "c1"
                        else PlannedQuery(
                            text=f"employer programme terms batch{k}",
                            language="en",
                            criterion_ids=["c2"],
                            intent="employer programme terms",
                        )
                    ],
                    further_search_value="none"
                    if answered or (cid == "c1" and c1_done)
                    else "high",
                    further_search_reason="diminishing returns: intent exhausted"
                    if cid == "c1" and c1_done
                    else "",
                )
            )
        return RoundAssessment(criteria=rows)

    return handler


def _plan(request: dict[str, Any]) -> BaseModel:
    from research_engine.pipeline.schemas import QueryPlan

    return QueryPlan(
        queries=[
            PlannedQuery(
                text="family media kit audience rates wording0", language="en", criterion_ids=["c1"]
            ),
            PlannedQuery(
                text="employer programme terms batch0",
                language="en",
                criterion_ids=["c2"],
                intent="employer programme terms",
            ),
        ]
    )


@INTEGRATION
async def test_intents_cool_productive_work_continues_and_the_run_stops_sufficient(harness):
    brief = replace(
        harness.brief(max_rounds=10, queries_per_round=2),
        required_languages=("en",),
        source_policy=open_web(),
    )
    requests: list[dict[str, Any]] = []
    web = scenario_web()
    model = ScriptedModel(handlers(planner=_plan, assessor=scenario_assessor(requests)))
    outcome = await run(brief, harness.deps(model, web))

    kits = [t for t, _ in web.searches if "media kit" in t]
    programmes = [t for t, _ in web.searches if "employer programme" in t]
    assert 3 <= len(kits) <= 4, kits  # two unproductive, cooled, one retry: exhausted
    assert len(programmes) >= 3  # the productive intent is never cooled
    assert outcome.stop is StopReason.SUFFICIENT and outcome.report_markdown
    assert outcome.criteria["c1"].exhausted and "1 incomplete but exhausted" in outcome.summary()
    assert web.fetches.count(WALL) == 1  # the refused original is not fetched again
    last = requests[-1]["discovery"]
    assert {"url": WALL, "outcome": "access"} in last["unreachable"]
    kit_intent = next(i for i in last["intents"] if "c1" in i["criteria"])
    assert kit_intent["state"] == "exhausted" and kit_intent["progress"] == 0
    programme = next(i for i in last["intents"] if i["id"] == intent_id("employer programme terms"))
    assert programme["explicit"] and programme["progress"] >= 3

    # A later run in the same project: the refused URL stays unreachable (exact URL).
    web2 = scenario_web()
    model2 = ScriptedModel(handlers(planner=_plan, assessor=scenario_assessor([])))
    await run(
        replace(brief, limits=replace(brief.limits, max_rounds=2)), harness.deps(model2, web2)
    )
    assert WALL not in web2.fetches


def none_assessor(request: dict[str, Any]) -> BaseModel:
    """Every criterion partial with no further search value; each round proposes one
    new search that finds nothing, so rounds keep doing work."""
    none_assessor.calls += 1  # type: ignore[attr-defined]
    return RoundAssessment(
        criteria=[
            CriterionAssessment(
                criterion_id=c["id"],
                state="partial",
                answer="fixture",
                evidence_refs=[e["ref"] for e in request.get("evidence", [])][:1],
                gaps=["not publicly documented"],
                next_queries=[
                    PlannedQuery(
                        text=f"nothing here {none_assessor.calls}",  # type: ignore[attr-defined]
                        language="en",
                        criterion_ids=[c["id"], "c9"],
                    )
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
async def test_sufficient_is_reported_when_nothing_useful_remains(harness):
    none_assessor.calls = 0  # type: ignore[attr-defined]
    brief = replace(
        harness.brief(max_rounds=6), required_languages=("en",), source_policy=open_web()
    )
    outcome = await run(
        brief, harness.deps(ScriptedModel(handlers(assessor=none_assessor)), one_page())
    )
    assert outcome.stop is StopReason.SUFFICIENT
    assert all(c.exhausted for c in outcome.criteria.values())
    assert "2 incomplete but exhausted" in outcome.summary()


@INTEGRATION
async def test_sufficient_waits_while_extraction_or_verification_is_pending(harness):
    from research_engine.pipeline.assess import Assessment
    from research_engine.pipeline.extract import extract
    from research_engine.pipeline.loop import _sufficient
    from research_engine.pipeline.verify import verify

    brief = replace(harness.brief(), required_languages=("en",), source_policy=open_web())
    s = await stage(harness, one_page(), brief=brief)
    await retain(s, await search(s, [Query("x", "en", ("c1",))]))
    done = Assessment(
        {
            c.criterion_id: CriterionState(
                c.criterion_id,
                CriterionStatus.PARTIAL,
                "x",
                search_value="none",
                search_value_reason="not publicly documented",
            )
            for c in brief.criteria
        },
        "sig",
    )
    knowledge = Knowledge(harness.database)
    assert not await _sufficient(s, knowledge, done, None)  # passages not extracted
    await extract(s)
    assert not await _sufficient(s, knowledge, done, None)  # links not verified
    await verify(s)
    assert await _sufficient(s, knowledge, done, None)
    assert not await _sufficient(s, knowledge, done, 2)  # never in the first two rounds


def test_none_without_a_reason_counts_as_low():
    from research_engine.pipeline.assess import _search_value

    row = CriterionAssessment(
        criterion_id="c1",
        state="partial",
        answer="x",
        evidence_refs=[],
        gaps=[],
        next_queries=[],
        further_search_value="none",
    )
    assert _search_value(row, CriterionStatus.PARTIAL) == "low"
    assert _search_value(row, CriterionStatus.ANSWERED) == "none"
