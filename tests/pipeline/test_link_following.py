"""Permission-aware link-following and the deterministic extractor checks.

Real database; only the model, search and fetch boundaries are fakes. The scripted
planner chooses links by a fixed rule, so these tests check the plumbing (what is
recorded, offered, fetched, retried and bounded), not how a live model chooses.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from pipeline_fakes import (
    FakeWeb,
    Page,
    ScriptedModel,
    html,
    verify_all,
)
from pipeline_harness import PERMITTED, Harness, handlers
from pydantic import BaseModel
from sqlalchemy import func, select
from test_stages import stage

from research_engine.agents.evidence import ExtractionChoices
from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    Claim,
    DocumentLink,
    LinkState,
    SourcePassage,
)
from research_engine.pipeline.assess import assess
from research_engine.pipeline.brief import Mode, SourcePolicy, SourceRule
from research_engine.pipeline.caller import canonical
from research_engine.pipeline.discovery import Candidate, Query
from research_engine.pipeline.extract import extract
from research_engine.pipeline.follow import (
    MAX_ATTEMPTS,
    Offer,
    interleave,
    offers,
    pending,
    pending_count,
    record_choices,
    settle,
    sorting_control,
)
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.links import ancestor, resolve, unreadable
from research_engine.pipeline.loop import run
from research_engine.pipeline.outcome import StopReason
from research_engine.pipeline.plan import research_plan, with_links
from research_engine.pipeline.retain import retain
from research_engine.pipeline.schemas import LinkChoice, PlannedQuery, ResearchPlan
from research_engine.pipeline.verify import verify
from research_engine.pipeline.work import Plan, Status, seed

SITE = f"https://{PERMITTED}"
INDEX = f"{SITE}/catalogue/"
PRICING = f"{SITE}/pricing"
MONTHLY = f"{SITE}/catalogue/monthly/"
QUERY = Query("catalogue", "en", ("c1",))
OTHER_HOST = "docs.example.org"


# --------------------------------------------------------------------------- fakes


def extract_marked(request: dict[str, Any]) -> ExtractionChoices:
    """One claim per passage carrying a criterion marker; none for listings."""
    claims = [
        {
            "text": f"Fixture claim: {p['text'][:120]}",
            "kind": "direct",
            "requirement_ids": [
                c["id"] for c in request["criteria"] if f"[{c['id']}]" in p["text"]
            ],
            "applicable_jurisdictions": [],
            "legal_origin": None,
            "time_period": None,
            "units": None,
            "denominator": None,
            "references": [{"passage_id": p["ref"], "stance": "supporting"}],
        }
        for p in request["passages"]
        if "[c" in p["text"]
    ]
    return ExtractionChoices.model_validate(
        {
            "claims": claims,
            "passages": [
                {
                    "passage_id": p["ref"],
                    "languages": ["en"],
                    "material": True,
                    "status": "complete",
                    "rationale": "Fixture",
                }
                for p in request["passages"]
            ],
            "overflow": False,
            "unresolved_questions": [],
        }
    )


def extract_each_sentence(request: dict[str, Any]) -> ExtractionChoices:
    """One claim per marked sentence: plenty of evidence for packing tests."""
    choices = extract_marked(request)
    claims = [
        claim.model_copy(update={"text": f"Fixture claim: {sentence.strip()[:100]} " + "x" * 400})
        for p in request["passages"]
        for sentence in p["text"].split(".")
        if "[c1]" in sentence
        for claim in extract_marked({**request, "passages": [{**p, "text": "[c1] [c2]"}]}).claims
    ]
    return choices.model_copy(update={"claims": claims[:40]})  # the schema's reply limit


def plan_and_follow(choose: Callable[[dict[str, Any]], bool]) -> Callable[..., BaseModel]:
    """The fixture search for every gap to plan now, plus every offered link
    ``choose`` accepts (serving every open gap)."""

    def handler(request: dict[str, Any]) -> BaseModel:
        refs = [g["ref"] for g in request.get("gaps", [])]
        now = [g["ref"] for g in request.get("gaps", []) if g.get("plan_now")]
        queries = [
            PlannedQuery(
                text="agricultural loan terms",
                language="en",
                criterion_ids=request["researched_here"],
                gap_refs=now,
            )
        ]
        picks = [
            LinkChoice(ref=link["ref"], gap_refs=refs, reason="fixture")
            for link in request.get("unread_links", [])
            if choose(link)
        ][:6]
        return ResearchPlan(queries=queries if now else [], follow_links=picks if refs else [])

    return handler


def catalogue_web(**extra: Page) -> FakeWeb:
    index = Page(
        "<html><head><title>Catalogue</title></head><body>"
        "<nav><a href='/pricing'>Pricing</a> <a href='/about'>About us</a></nav>"
        "<h1>Data catalogue</h1><p>Browse the tables.</p>"
        "<p><a href='monthly/'>monthly/</a> <a href='../'>Parent Directory</a> "
        "<a href='mailto:office@example.gov'>Write to us</a> <a href='#top'>Top</a></p>"
        "</body></html>"
    )
    monthly = Page(
        "<html><head><title>Index of /catalogue/monthly/</title></head><body>"
        "<h1>Index of /catalogue/monthly/</h1><pre><a href='../'>Parent Directory</a>\n"
        "<a href='2024.csv'>2024.csv</a>\n<a href='archive.zip'>archive.zip</a></pre>"
        "</body></html>"
    )
    pages = {
        INDEX: index,
        PRICING: html("Pricing", "Plans cost 10 EUR per month [c1]."),
        MONTHLY: monthly,
        f"{SITE}/about": html("About", "We publish statistics [c2]."),
        f"{SITE}/catalogue/monthly/2024.csv": Page("year,value\n2024,7 [c2]\n", "text/csv"),
        **extra,
    }
    return FakeWeb(pages=pages, results_by_language={"en": [INDEX], "hu": [INDEX]})


async def link_rows(harness: Harness) -> list[DocumentLink]:
    async with harness.database.transaction() as session:
        rows = await session.scalars(
            select(DocumentLink)
            .where(DocumentLink.project_id == harness.project.id)
            .order_by(DocumentLink.created_at, DocumentLink.ordinal)
        )
        return list(rows)


async def link_states(harness: Harness) -> dict[str, LinkState]:
    async with harness.database.transaction() as session:
        rows = await session.scalars(
            select(LinkState).where(LinkState.project_id == harness.project.id)
        )
        return {row.url: row for row in rows}


async def document_for(harness: Harness, url_part: str) -> AcquisitionDocument:
    from research_engine.db.models import Source

    async with harness.database.transaction() as session:
        return (
            await session.scalars(
                select(AcquisitionDocument)
                .join(Source, Source.id == AcquisitionDocument.source_id)
                .where(
                    AcquisitionDocument.project_id == harness.project.id,
                    Source.canonical_url.endswith(url_part),
                )
                .order_by(AcquisitionDocument.created_at)
            )
        ).all()[-1]


# --------------------------------------------------------------------------- resolution


def test_relative_base_and_unfollowable_links():
    page = f"{SITE}/docs/v3/index.html"
    assert resolve(page, None, "rate-limits.html") == f"{SITE}/docs/v3/rate-limits.html"
    assert resolve(page, "/docs/v2/", "rate-limits.html") == f"{SITE}/docs/v2/rate-limits.html"
    assert resolve(page, None, "../v2/a.html?utm_source=x&b=1#s") == f"{SITE}/docs/v2/a.html?b=1"
    assert resolve(page, "javascript:void(0)", "a.html") == f"{SITE}/docs/v3/a.html"
    for href in ("#auth", "mailto:a@b.c", "javascript:go()", "tel:123", "http://localhost/x", ""):
        assert resolve(page, None, href) is None
    assert ancestor(f"{SITE}/a/b/", f"{SITE}/a/") and not ancestor(f"{SITE}/a/", f"{SITE}/a/b/")
    assert not ancestor(f"{SITE}/a/b/", f"{SITE}/a/?C=N;O=D")  # a query is not a parent
    assert unreadable(f"{SITE}/f/archive.ZIP") and not unreadable(f"{SITE}/f/2024.csv")


def test_navigation_is_interleaved_not_excluded():
    def link(ordinal: int, navigation: bool) -> DocumentLink:
        return DocumentLink(ordinal=ordinal, navigation=navigation)

    order = interleave([link(0, True), link(1, True), *(link(i, False) for i in range(2, 7))])
    assert [(x.ordinal, x.navigation) for x in order][:3] == [(2, False), (3, False), (0, True)]
    assert sum(x.navigation for x in order) == 2


def test_links_fill_only_the_room_left_in_the_request():
    request = {"criteria": [], "evidence": [{"claim": "x" * 5000}], "refs": {"E1": "evidence"}}
    unread = [
        Offer(f"{SITE}/p{i}", f"Link {i}", None, "c" * 280, "Page", False, 1, 1) for i in range(40)
    ]
    limit = len(canonical(request)) + 3000
    body, carried = with_links(request, unread, limit)
    assert 0 < len(carried) < 40 and len(canonical(body)) <= limit
    assert body["evidence"] == request["evidence"]  # evidence is never displaced
    assert list(carried) == [f"L{i}" for i in range(1, len(carried) + 1)]
    assert with_links(request, unread, len(canonical(request)))[1] == {}
    assert len(with_links(request, unread, 10**6)[1]) == 40


def test_only_a_listings_own_sort_controls_are_recognised():
    listing = f"{SITE}/data/"
    for url in (f"{listing}?C=N%3BO%3DD", f"{listing}?C=M&O=A", f"{listing}?C=S"):
        assert sorting_control(listing, url)
    for url in (
        f"{listing}?page=2",  # pagination of the same path
        f"{listing}?C=N&page=2",  # sorting plus another parameter
        f"{SITE}/other/?C=N%3BO%3DD",  # another path
        f"{listing}?C=Z",  # not a server-index column
        f"{SITE}/report?C=N",  # not the listing's path
        listing,
    ):
        assert not sorting_control(listing, url), url


async def test_offers_show_informative_records_and_skip_sort_controls(harness):
    listing = f"{SITE}/data/"
    page = Page(
        "<html><head><title>Index of /data/</title></head><body><h1>Index of /data/</h1>"
        "<table><tr><th><a href='?C=N;O=D'>Name</a></th><th><a href='?C=M;O=A'>Last modified</a>"
        "</th></tr>"
        "<tr><td><a href='daily/'><img src='/icons/folder.gif' alt=''></a></td>"
        "<td><a href='daily/'>daily/</a></td><td>2026-12-04 10:00</td><td>-</td></tr>"
        "<tr><td><a href='?page=2'>Next page</a></td><td>-</td></tr></table></body></html>"
    )
    s = await stage(harness, FakeWeb(pages={listing: page}))
    await retain(s, [Candidate(listing, "", QUERY)])
    recorded = await link_rows(harness)
    daily = [r for r in recorded if r.url == f"{listing}daily/"]
    assert len(daily) == 2 and {r.anchor_text for r in daily} == {"", "daily/"}  # both kept
    shown = {o.url: o for o in await offers(s)}
    assert shown[f"{listing}daily/"].text == "daily/"  # the named record, not the icon
    assert f"{listing}?page=2" in shown  # a legitimate query URL is still offered
    assert not any("C=" in url for url in shown)  # sort controls are not


# --------------------------------------------------------------------------- recording


async def test_only_links_inside_retained_passages_are_recorded(harness):
    early = "".join(f"<p>Opening paragraph {i} about the products.</p>" for i in range(3))
    late = "".join(
        f"<p>Later paragraph {i} with much more text to fill space.</p>" for i in range(200)
    )
    page = Page(
        f"<html><body><h1>Products</h1>{early}<p>See <a href='/specs'>detailed specifications</a>"
        f".</p>{late}<h2>Withheld section</h2><p><a href='/secret'>Hidden price list</a></p>"
        "</body></html>"
    )
    rule = SourceRule(domain=PERMITTED, full_document=False, max_passage_chars=2400)
    brief = replace(harness.brief(), source_policy=SourcePolicy(frozenset(), rules=(rule,)))
    url = f"{SITE}/products"
    s = await stage(harness, FakeWeb(pages={url: page}), brief=brief)
    await retain(s, [Candidate(url, "", QUERY)])
    [link] = await link_rows(harness)
    assert link.url == f"{SITE}/specs" and link.anchor_text == "detailed specifications"
    assert link.heading == "Products" and link.depth == 1
    async with harness.database.transaction() as session:
        passage = await session.get(SourcePassage, link.passage_id)
        withheld = await session.scalars(
            select(SourcePassage).where(
                SourcePassage.acquisition_document_id == link.acquisition_document_id,
                SourcePassage.text.is_(None),
            )
        )
        withheld_rows = list(withheld)
    assert passage is not None and passage.text is not None
    assert link.anchor_text in passage.text
    async with harness.database.transaction() as session:
        kept = await session.scalars(
            select(SourcePassage.text)
            .where(
                SourcePassage.acquisition_document_id == link.acquisition_document_id,
                SourcePassage.text.is_not(None),
            )
            .order_by(SourcePassage.start_offset)
        )
        retained_text = " ".join("".join(t or "" for t in kept).split())
    assert link.context in retained_text  # quoted from permitted text only
    assert withheld_rows  # the late links sit in withheld passages
    assert not any("Hidden" in (link.context + link.anchor_text) for link in [link])
    document = await document_for(harness, "/products")
    assert document.provenance["links"]["outside_retained_text"] == 1


async def test_relative_links_resolve_against_the_redirect_target(harness):
    old, new = f"{SITE}/old", f"{SITE}/new/page.html"
    web = FakeWeb(
        pages={
            old: Page("", redirect_to=new),
            new: Page("<html><body><p><a href='detail.html'>Detail table</a></p></body></html>"),
        }
    )
    s = await stage(harness, web)
    await retain(s, [Candidate(old, "", QUERY)])
    [link] = await link_rows(harness)
    assert link.url == f"{SITE}/new/detail.html" and link.href == "detail.html"


# --------------------------------------------------------------------------- following


async def test_navigation_links_and_evidence_free_listings_are_followed(harness):
    model = ScriptedModel(
        handlers(
            extractor=extract_marked,
            verifier=verify_all(),
            planner=plan_and_follow(
                lambda link: link["text"] in {"Pricing", "monthly/", "2024.csv"}
            ),
        )
    )
    web = catalogue_web()
    outcome = await run(harness.brief(), harness.deps(model, web))

    first = next(r for role, r in model.calls if role == "planner" and r.get("unread_links"))
    offered = {link["text"]: link for link in first["unread_links"]}
    assert offered["Pricing"].get("in_navigation") is True  # navigation is offered
    assert "monthly/" in offered and "Parent Directory" not in offered
    assert not {"Write to us", "Top"} & set(offered)
    assert len(canonical(first)) <= 60_000

    assert PRICING in web.fetches and MONTHLY in web.fetches  # the listing had no evidence
    states = await link_states(harness)
    assert states[PRICING].status == "fetched" and states[MONTHLY].status == "fetched"
    monthly = await document_for(harness, "/catalogue/monthly/")
    assert monthly.provenance["depth"] == 1
    assert monthly.provenance["discovered_via"]["kind"] == "link"
    texts = {link["text"] for role, r in model.calls for link in r.get("unread_links", [])}
    assert "archive.zip" not in texts  # an unreadable format is never offered
    assert not any(r.get("unread_links") for role, r in model.calls if role == "assessor")
    assert outcome.stop in {StopReason.ANSWERED, StopReason.MAX_ROUNDS}


async def test_selected_links_stay_work_until_fetched(harness):
    model = ScriptedModel(
        handlers(
            extractor=extract_marked,
            planner=plan_and_follow(lambda link: link["text"] in {"Pricing", "About us"}),
        )
    )
    web = catalogue_web()
    brief = harness.brief(documents_per_round=1, max_rounds=6)
    outcome = await run(brief, harness.deps(model, web))
    assert PRICING in web.fetches and f"{SITE}/about" in web.fetches
    assert web.fetches.index(PRICING) != web.fetches.index(f"{SITE}/about")
    states = await link_states(harness)
    assert {states[PRICING].status, states[f"{SITE}/about"].status} == {"fetched"}
    assert outcome.stop is StopReason.ANSWERED  # it did not stop with link work left


async def test_pending_links_follow_the_assessors_order_not_url_order(harness):
    about = f"{SITE}/about"
    s = await stage(harness, catalogue_web())
    await retain(s, [Candidate(INDEX, "", QUERY)])
    # Alphabetical order would be about, catalogue/monthly, pricing.
    await record_choices(s, await offers(s), {PRICING: ["c1"], MONTHLY: ["c2"], about: ["c2"]})
    assert [c.url for c in await pending(s)] == [PRICING, MONTHLY, about]


async def test_a_later_assessment_reprioritises_queued_links(harness):
    about = f"{SITE}/about"
    s = await stage(harness, catalogue_web())
    await retain(s, [Candidate(INDEX, "", QUERY)])
    await record_choices(s, await offers(s), {PRICING: ["c1"], MONTHLY: ["c2"]})
    shown = await offers(s)
    assert [(o.url, o.queued) for o in shown[:2]] == [(PRICING, True), (MONTHLY, True)]
    assert shown[0].wire("L1")["queued"] is True and "queued" not in shown[2].wire("L3")
    await record_choices(s, shown, {about: ["c2"], MONTHLY: ["c1"]})
    assert [c.url for c in await pending(s)] == [about, MONTHLY, PRICING]
    states = await link_states(harness)
    assert states[PRICING].status == "selected" and states[PRICING].offers == 0  # still queued
    assert states[MONTHLY].criterion_ids == ["c2", "c1"]


async def test_queued_links_retained_through_another_path_are_not_work_left(harness):
    s = await stage(harness, catalogue_web())
    await retain(s, [Candidate(INDEX, "", QUERY)])
    await record_choices(s, await offers(s), {PRICING: ["c1"], MONTHLY: ["c2"]})
    assert await pending_count(s) == 2
    await retain(s, [Candidate(PRICING, "Pricing", QUERY)])  # found by search instead
    assert await pending_count(s) == 1
    assert PRICING not in [o.url for o in await offers(s)]
    assert [c.url for c in await pending(s)] == [MONTHLY]
    assert (await link_states(harness))[PRICING].status == "fetched"


async def test_link_fetches_share_the_existing_fetch_ceiling(harness):
    model = ScriptedModel(
        handlers(
            extractor=extract_marked, planner=plan_and_follow(lambda x: x["text"] == "Pricing")
        )
    )
    web = catalogue_web()
    outcome = await run(harness.brief(max_fetches=1), harness.deps(model, web))
    assert outcome.stop is StopReason.RESOURCE_LIMIT
    assert PRICING not in web.fetches
    assert "Selected links not yet fetched: 1" in outcome.dossier_markdown


async def test_retained_only_and_synthesis_modes_follow_nothing(harness):
    s = await stage(harness, catalogue_web())
    await retain(s, [Candidate(INDEX, "", QUERY)])
    shown = await offers(s)
    await record_choices(s, shown, {PRICING: ["c1"]})
    for mode in (Mode.RETAINED_ONLY, Mode.SYNTHESIS_ONLY):
        other = replace(s, brief=replace(s.brief, mode=mode))
        assert await offers(other) == [] and await pending(other) == []
    assert [c.url for c in await pending(s)] == [PRICING]


async def test_recoverable_failures_retry_and_permanent_failures_stop(harness):
    flaky = f"{SITE}/flaky"
    gone = f"{SITE}/gone"
    index = Page(
        f"<html><body><p><a href='{flaky}'>Price list</a> <a href='{gone}'>Old table</a></p>"
        "</body></html>"
    )
    web = FakeWeb(pages={INDEX: index, flaky: Page("busy", status=503)})
    s = await stage(harness, web)
    await retain(s, [Candidate(INDEX, "", QUERY)])
    await record_choices(s, await offers(s), {flaky: ["c1"], gone: ["c1"]})
    for attempt in range(1, MAX_ATTEMPTS + 1):
        todo = await pending(s)
        assert flaky in [c.url for c in todo]
        summary = await retain(s, todo)
        await settle(s, todo, summary)
        states = await link_states(harness)
        assert states[flaky].status == "failed" and states[flaky].attempts == attempt
        assert states[gone].attempts == MAX_ATTEMPTS  # 404: permanent after one try
    assert await pending(s) == []  # attempts exhausted: no longer work


async def test_decisions_apply_only_to_their_frozen_policy(harness):
    guide = f"https://{OTHER_HOST}/guide"
    index = Page(f"<html><body><p><a href='{guide}'>Integration guide</a></p></body></html>")
    s = await stage(harness, FakeWeb(pages={INDEX: index}))
    await retain(s, [Candidate(INDEX, "", QUERY)])
    assert await offers(s) == []  # not permitted under this policy
    await record_choices(
        s, [Offer(guide, "Integration guide", None, "", "Catalogue", False, 1, 1)], {guide: ["c1"]}
    )
    assert await pending(s) == []  # refused: settled as denied under this policy
    assert (await link_states(harness))[guide].status == "denied"
    wider = SourcePolicy(frozenset({PERMITTED, OTHER_HOST}))
    other = replace(s, brief=replace(s.brief, source_policy=wider))
    assert [o.url for o in await offers(other)] == [guide]  # a new policy decides afresh


async def test_duplicates_cycles_and_depth_are_bounded(harness):
    a, b, c, d = (f"{SITE}/{name}" for name in ("a", "b", "c", "d"))
    web = FakeWeb(
        pages={
            a: Page(
                f"<html><body><p><a href='{b}'>B</a> <a href='{c}'>C table</a></p></body></html>"
            ),
            b: Page(
                f"<html><body><p><a href='{a}'>A</a> <a href='{c}'>C again</a></p></body></html>"
            ),
            d: Page(f"<html><body><p><a href='{SITE}/e'>Deeper</a></p></body></html>"),
        }
    )
    s = await stage(harness, web, brief=harness.brief(max_link_depth=1))
    await retain(s, [Candidate(a, "", QUERY), Candidate(b, "", QUERY)])
    await retain(s, [Candidate(d, "", QUERY, depth=1)])  # reached by one link already
    shown = await offers(s)
    assert [o.url for o in shown] == [c]  # A and B are retained; E is too deep
    assert shown[0].referrers == 2 and shown[0].wire("L1")["linking_documents"] == 2


async def test_planner_request_keeps_its_gaps_under_link_pressure(harness):
    body = "".join(
        f"<p>Plan {i} costs {i} EUR per month [c1] [c2].</p>"
        + "".join(f"<a href='/plans/{i}/{j}'>Plan {i} detail {j}</a> " for j in range(4))
        for i in range(120)
    )
    page = Page(f"<html><body><h1>Plans</h1>{body}</body></html>")
    model = ScriptedModel(
        {
            "extractor": extract_each_sentence,
            "verifier": verify_all(),
            "planner": plan_and_follow(lambda link: False),
            "assessor": lambda r: ResearchPlan(),  # never called here
        }
    )
    limit = 20_000
    s = await stage(harness, FakeWeb(pages={PRICING: page}), model, max_context_chars=limit)
    s = replace(s, execution={"available_actions": ["search", "fetch", "follow_links"]})
    await retain(s, [Candidate(PRICING, "", QUERY)])
    await extract(s)
    await verify(s)
    plan = Plan()
    seed(plan, s.brief, None)
    statuses = dict.fromkeys(plan.gaps, Status.NEEDS_PLANNING)
    await research_plan(s, s, plan, statuses, None, 1)
    [request] = [r for role, r in model.calls if role == "planner"]
    assert len(canonical(request)) <= limit
    assert request["unread_links"]  # links get room
    assert {g["criterion_id"] for g in request["gaps"]} == {"c1", "c2"}  # gaps never displaced
    assert len(canonical(request["unread_links"])) <= limit // 4 + 200  # bounded share
    states = await link_states(harness)
    assert all(st.status == "offered" and st.offers == 1 for st in states.values())
    # The assessor's request carries evidence only: no links, no discovery.
    knowledge = Knowledge(harness.database)
    model.handlers["assessor"] = __import__("pipeline_fakes").assess_from_evidence()
    await assess(s, knowledge, None)
    [assessed] = [r for role, r in model.calls if role == "assessor"]
    assert "unread_links" not in assessed and "discovery" not in assessed
    assert len(canonical(assessed)) <= limit and assessed["evidence"]


async def test_following_never_rewrites_history(harness):
    s = await stage(harness, catalogue_web())
    await retain(s, [Candidate(INDEX, "", QUERY)])

    async def snapshot() -> list[str]:
        async with harness.database.transaction() as session:
            docs = await session.execute(
                select(AcquisitionDocument.id, AcquisitionDocument.raw_content_hash,
                       AcquisitionDocument.text_hash, AcquisitionDocument.provenance)
                .where(AcquisitionDocument.project_id == harness.project.id)
            )  # fmt: skip
            passages = await session.execute(
                select(SourcePassage.id, SourcePassage.content_hash, SourcePassage.text).where(
                    SourcePassage.project_id == harness.project.id
                )
            )
            links = await session.execute(
                select(DocumentLink.id, DocumentLink.url, DocumentLink.anchor_text,
                       DocumentLink.context, DocumentLink.updated_at, DocumentLink.version)
                .where(DocumentLink.project_id == harness.project.id)
            )  # fmt: skip
            return sorted(repr(tuple(r)) for r in [*docs.all(), *passages.all(), *links.all()])

    before = await snapshot()
    await record_choices(s, await offers(s), {PRICING: ["c1"], MONTHLY: ["c1"]})
    todo = await pending(s)
    await settle(s, todo, await retain(s, todo))
    after = await snapshot()
    assert set(before) <= set(after)  # earlier versions, passages and links untouched
    assert len(after) > len(before)


# --------------------------------------------------------------------------- extractor checks


def extract_bad_claims(request: dict[str, Any]) -> ExtractionChoices:
    p = {x["text"].split()[0]: x["ref"] for x in request["passages"]}
    base = {
        "kind": "direct",
        "requirement_ids": ["c1"],
        "applicable_jurisdictions": [],
        "legal_origin": None,
        "time_period": None,
        "units": None,
        "denominator": None,
    }
    one, two = p["Alpha"], p["Beta"]
    claims = [
        {**base, "text": "Alpha sells plan P1 at 10 EUR.", "references": [{"passage_id": one, "stance": "supporting"}]},
        {**base, "text": "Both pages list prices.", "references": [{"passage_id": one, "stance": "supporting"}, {"passage_id": two, "stance": "supporting"}]},
        {**base, "text": f"{two} is titled Beta prices.", "references": [{"passage_id": two, "stance": "supporting"}]},
        {**base, "text": "Beta charges 12 EUR.", "references": [{"passage_id": two, "stance": "supporting"}]},
    ]  # fmt: skip
    return ExtractionChoices.model_validate(
        {
            "claims": claims,
            "passages": [
                {
                    "passage_id": x["ref"],
                    "languages": ["en"],
                    "material": True,
                    "status": "complete",
                    "rationale": "Fixture",
                }
                for x in request["passages"]
            ],  # fmt: skip
            "overflow": False,
            "unresolved_questions": [],
        }
    )


async def test_invalid_claim_structures_are_rejected_before_verification(harness):
    alpha, beta = f"{SITE}/alpha", f"{SITE}/beta"
    web = FakeWeb(
        pages={
            alpha: html("Alpha", "Alpha offers plan P1 for 10 EUR [c1]."),  # P1: a real plan name
            beta: html("Beta", "Beta charges 12 EUR [c1]."),
        }
    )
    model = ScriptedModel({"extractor": extract_bad_claims, "verifier": verify_all()})
    s = await stage(harness, web, model)
    await retain(s, [Candidate(alpha, "", QUERY), Candidate(beta, "", QUERY)])
    summary = await extract(s)
    async with harness.database.transaction() as session:
        texts = set(
            await session.scalars(select(Claim.text).where(Claim.project_id == harness.project.id))
        )
        [record] = (
            await session.scalars(
                select(AgentExecution.output).where(
                    AgentExecution.project_id == harness.project.id,
                    AgentExecution.agent == "extractor",
                )
            )
        ).all()
    # The legitimate identifier is kept; the cross-document and leaking claims are not.
    assert texts == {"Alpha sells plan P1 at 10 EUR.", "Beta charges 12 EUR."}
    assert summary.rejected == 2
    reasons = " ".join(record["rejected"])
    assert "2 document versions" in reasons and "request labels" in reasons


def test_label_pattern_ignores_identifiers_inside_words():
    from research_engine.pipeline.extract import LABEL

    assert LABEL.findall("P1 and D2, C10.") == ["P1", "D2", "C10"]
    assert LABEL.findall("CP1 P1x D1-2 v.C3 ISO/P2 P0") == []


async def test_an_exhausted_gaps_queued_link_is_not_fetched_while_research_goes_on(harness):
    """A link chosen for one gap waits for a free slot; the gap is exhausted before
    it gets one. Research on another gap continues and later leaves slots free; the
    exhausted gap's link is never fetched, and its records stay."""
    from pipeline_fakes import open_gap
    from test_open_web_policy import open_web

    from research_engine.pipeline.schemas import CriterionAssessment, GapReport, RoundAssessment

    hub, detail, other = f"{SITE}/hub", f"{SITE}/detail", f"{SITE}/c2"
    web = FakeWeb(
        pages={
            hub: Page(
                "<html><head><title>Hub</title></head><body><p>Programme hub.</p>"
                f"<p><a href='{detail}'>Detailed loan conditions</a></p></body></html>"
            ),
            detail: html("Detail", "Loans carry 3 percent [c1]."),
            other: html("Other", "Surveys run yearly [c2]."),
        },
        results_by_term={"programme hub": [hub], "survey schedule": [other]},
    )
    requests: list[dict[str, Any]] = []

    def planner(request: dict[str, Any]) -> BaseModel:
        requests.append(request)
        now = {g["criterion_id"]: g["ref"] for g in request["gaps"] if g["plan_now"]}
        if len(requests) == 1:
            text, refs = "programme hub", list(now.values())
            return ResearchPlan(
                queries=[
                    PlannedQuery(
                        text=text, language="en", criterion_ids=["c1", "c2"], gap_refs=refs
                    )
                ]
            )
        links = [
            LinkChoice(ref=link["ref"], gap_refs=[now["c1"]], reason="fixture")
            for link in request.get("unread_links", [])
            if link["url"] == detail and "c1" in now
        ]
        text = "survey schedule" if len(requests) == 2 else f"survey archive {len(requests)}"
        queries = (
            [PlannedQuery(text=text, language="en", criterion_ids=["c2"], gap_refs=[now["c2"]])]
            if "c2" in now
            else []
        )
        return ResearchPlan(queries=queries, follow_links=links)

    assessments: list[int] = []

    def assessor(request: dict[str, Any]) -> BaseModel:
        assessments.append(1)
        return RoundAssessment(
            criteria=[
                CriterionAssessment(
                    criterion_id=c["id"],
                    state="unanswered",
                    answer="fixture",
                    evidence_refs=[],
                    gaps=[
                        GapReport(text=f"{c['id']} missing", continues=open_gap(request, c["id"]))
                    ],
                    # After the link was chosen, the assessor sees no value in more on c1.
                    further_search_value="none"
                    if c["id"] == "c1" and len(assessments) > 1
                    else "high",
                    further_search_reason="fixture: nothing further is published",
                )
                for c in request["criteria"]
            ]
        )

    brief = replace(
        harness.brief(max_rounds=4, documents_per_round=1),
        required_languages=("en",),
        source_policy=open_web(),
    )
    await run(brief, harness.deps(ScriptedModel(handlers(planner=planner, assessor=assessor)), web))

    chosen = [
        r for r in requests if any(link["url"] == detail for link in r.get("unread_links", []))
    ]
    assert chosen, "the scenario never offered the link"
    assert ("survey archive 3", "en") in web.searches  # research on c2 went on
    assert detail not in web.fetches
    async with harness.database.transaction() as session:
        state = await session.scalar(select(LinkState).where(LinkState.url == detail))
        records = await session.scalar(
            select(func.count()).select_from(DocumentLink).where(DocumentLink.url == detail)
        )
    assert state is not None and state.status == "offered" and state.criterion_ids
    assert state.provenance["released"] and records
