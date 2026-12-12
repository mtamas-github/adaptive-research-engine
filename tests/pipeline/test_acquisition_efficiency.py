"""Acquisition efficiency: identical content reached through a redirect or a URL
variant is not stored, extracted or verified again, and link offers stay with the
criteria that still have gaps.

Regression cases for failures observed in live business research (Phase E): a
search hit that redirected to an already retained page was fetched and processed
again, and the planner was offered links from documents of unrelated criteria.
Real database; search, fetch and model are fakes."""

from __future__ import annotations

from dataclasses import replace

import pytest
from pipeline_fakes import FakeWeb, Page, ScriptedModel, extract_each_passage, verify_all
from pipeline_harness import PERMITTED, Harness
from sqlalchemy import func, select
from test_open_web_policy import open_web
from test_stages import acquire, stage

from research_engine.db.models import AcquisitionDocument, Source
from research_engine.pipeline.discovery import Query, search
from research_engine.pipeline.extract import extract
from research_engine.pipeline.follow import offers

pytestmark = pytest.mark.integration

SITE = f"https://{PERMITTED}"
RATES = f"{SITE}/rates"
MOVED = f"{SITE}/old/rates"
BODY = " ".join(
    f"Rate table row {i}: loans of {i} million carry {i % 7} percent." for i in range(40)
)


def page(stamp: str, body: str = BODY, links: str = "") -> Page:
    """The same readable text; ``stamp`` changes only the bytes (a dynamic page)."""
    return Page(
        f"<html><head><title>Rates</title><script>var t='{stamp}'</script></head>"
        f"<body><p>{body} [c1]</p>{links}</body></html>"
    )


async def documents(harness: Harness) -> int:
    async with harness.database.transaction() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(AcquisitionDocument)
            .where(AcquisitionDocument.project_id == harness.project.id)
        )
    return int(count or 0)


async def source_of(harness: Harness, url: str) -> Source:
    async with harness.database.transaction() as session:
        row = await session.scalar(
            select(Source).where(
                Source.project_id == harness.project.id, Source.canonical_url == url
            )
        )
    assert row is not None
    return row


def model() -> ScriptedModel:
    return ScriptedModel({"extractor": extract_each_passage(), "verifier": verify_all()})


async def test_a_redirect_to_retained_identical_content_is_not_processed_again(harness):
    web = FakeWeb(pages={RATES: page("first")}, results_by_term={"rates": [RATES]})
    first = await stage(harness, web, model())
    await acquire(first, [Query("rates", "en", ("c1",))])
    await extract(first)
    assert await documents(harness) == 1

    # Later the search finds an old address that redirects to the same page, whose
    # bytes differ (a per-request token) while its text is the same.
    web.pages = {RATES: page("second"), MOVED: Page("", redirect_to=RATES)}
    web.results_by_term = {"older rates": [MOVED]}
    again = model()
    second = await stage(harness, web, again)
    await acquire(second, [Query("older rates", "en", ("c1",))])
    await extract(second)
    assert web.fetches.count(MOVED) == 1
    assert await documents(harness) == 1  # nothing stored, so nothing to extract
    assert again.count("extractor") == 0
    aliases = (await source_of(harness, RATES)).provenance["aliases"]
    assert [a["url"] for a in aliases] == [MOVED]
    assert aliases[0]["discovered_via"]["kind"] == "search"

    # The old address is now known: a later hit on it is not fetched again.
    assert MOVED in await second.corpus.retained_urls(harness.project.id)
    third = await stage(harness, web, model())
    assert await search(third, [Query("older rates again", "en", ("c1",))]) == []
    assert web.fetches.count(MOVED) == 1


async def test_a_redirect_to_changed_content_is_a_new_version(harness):
    web = FakeWeb(pages={RATES: page("a")}, results_by_term={"rates": [RATES]})
    await acquire(await stage(harness, web, model()), [Query("rates", "en", ("c1",))])
    web.pages = {RATES: page("b", BODY + " Revised in March."), MOVED: Page("", redirect_to=RATES)}
    web.results_by_term = {"older rates": [MOVED]}
    second = await stage(harness, web, model())
    await acquire(second, [Query("older rates", "en", ("c1",))])
    assert await documents(harness) == 2  # a legitimate refresh of the same source
    assert [a["url"] for a in (await source_of(harness, RATES)).provenance["aliases"]] == [MOVED]


async def test_a_url_variant_with_identical_text_reuses_the_retained_version(harness):
    variant = f"{RATES}?ref=newsletter"
    other = "https://mirror.example.org/rates"
    short = f"{SITE}/note"
    brief = replace(harness.brief(), source_policy=open_web())
    web = FakeWeb(
        pages={
            RATES: page("a"),
            variant: page("b"),
            other: page("c"),
            short: page("d", "Short note"),
            f"{short}?ref=x": page("e", "Short note"),
        },
        results_by_term={"rates": [RATES, short], "variant": [variant, other, f"{short}?ref=x"]},
    )
    await acquire(await stage(harness, web, model(), brief=brief), [Query("rates", "en", ("c1",))])
    assert await documents(harness) == 2
    second = await stage(harness, web, model(), brief=brief)
    await acquire(second, [Query("variant", "en", ("c1",))])
    # The same site's variant is reused; another site, or a page too short to tell
    # from boilerplate, is retained as its own document.
    assert await documents(harness) == 4
    assert [a["url"] for a in (await source_of(harness, RATES)).provenance["aliases"]] == [variant]
    assert variant in await second.corpus.retained_urls(harness.project.id)


async def test_links_are_offered_only_from_documents_relevant_to_the_open_criteria(harness):
    """Phase E: the planner was offered links from documents of other criteria."""
    c1_page, c2_page = f"{SITE}/c1-index", f"{SITE}/c2-index"
    web = FakeWeb(
        pages={
            c1_page: page("a", links=f"<p><a href='{SITE}/c1-detail'>Detailed loan rates</a></p>"),
            c2_page: page(
                "b", "Survey methods", f"<p><a href='{SITE}/c2-detail'>Survey sample</a></p>"
            ),
        },
        results_by_term={"loans": [c1_page], "survey": [c2_page]},
    )
    first = await stage(harness, web, model())
    await acquire(first, [Query("loans", "en", ("c1",)), Query("survey", "en", ("c2",))])

    later = await stage(harness, web, model())  # a later run: nothing retrieved in it
    for_c1 = {o.url for o in await offers(later, criteria={"c1"})}
    assert f"{SITE}/c1-detail" in for_c1 and f"{SITE}/c2-detail" not in for_c1
    every = {o.url for o in await offers(later)}
    assert {f"{SITE}/c1-detail", f"{SITE}/c2-detail"} <= every
