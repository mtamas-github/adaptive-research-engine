"""Search, retain, extract and verify against the real database, faking only the
model, search and fetch boundaries (plan §8, phase 2)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from pipeline_fakes import (
    FakeWeb,
    Page,
    ScriptedModel,
    extract_each_passage,
    html,
    http_error,
    invalid_json,
    verify_all,
)
from pipeline_harness import DENIED, HITEL, LOANS, PERMITTED, ROLES, Harness, profile, two_page_web
from sqlalchemy import select, update

from research_engine.agents.evidence import ExtractionChoices
from research_engine.db.models import Evidence, SourceDocument, SourcePassage
from research_engine.pipeline.brief import Brief, SourcePolicy, SourceRule
from research_engine.pipeline.caller import Caller, canonical
from research_engine.pipeline.corpus import Corpus
from research_engine.pipeline.discovery import (
    Query,
    required_language_queries,
    search,
    unattempted,
)
from research_engine.pipeline.errors import IntegrityViolation, ProviderUnavailable
from research_engine.pipeline.extract import CHARS_PER_OUTPUT_TOKEN, extract
from research_engine.pipeline.ledger import Ledger
from research_engine.pipeline.plan import usable
from research_engine.pipeline.repository import Repository
from research_engine.pipeline.retain import retain
from research_engine.pipeline.schemas import PlannedQuery
from research_engine.pipeline.stage import Stage
from research_engine.pipeline.verify import verify

pytestmark = pytest.mark.integration


async def stage(
    harness: Harness,
    web: FakeWeb | None = None,
    model: ScriptedModel | None = None,
    *,
    brief: Brief | None = None,
    **profile_overrides: Any,
) -> Stage:
    brief = brief or harness.brief()
    web = web or two_page_web()
    model = model or ScriptedModel({"extractor": extract_each_passage(), "verifier": verify_all()})
    await harness.cancel_unfinished()  # a new run follows the previous one
    repo = Repository(harness.database)
    run = await repo.open(brief)
    ledger = Ledger(brief.limits, totals=run.totals, active_seconds=run.active_seconds)
    profiles = {role: profile(**profile_overrides) for role in ROLES}
    caller = Caller(model, profiles, dict.fromkeys(ROLES, "prompt"), ledger, repo, run, "policy")
    corpus = Corpus(harness.database, harness.storage)
    return Stage(brief, run, repo, corpus, ledger, caller, web, web)


async def acquire(s: Stage, queries: list[Query] | None = None) -> None:
    candidates = await search(s, queries or required_language_queries(s.brief))
    await retain(s, candidates)


# --------------------------------------------------------------------------- discovery


async def test_required_language_queries_run_once_per_project(harness):
    first = await stage(harness)
    queries = await unattempted(first, required_language_queries(first.brief))
    assert {q.language for q in queries} == {"en", "hu"}

    candidates = await search(first, queries)

    assert {c.url for c in candidates} == {LOANS, HITEL}
    assert first.ledger.totals.searches == 2
    assert first.ledger.totals.spent == Decimal("0.016")  # one credit each at $0.008
    second = await stage(harness)  # a new run of the same project
    assert await unattempted(second, required_language_queries(second.brief)) == []


async def test_candidates_are_balanced_across_queries_and_denials_recorded(harness):
    yields = {f"https://{PERMITTED}/yield-{i}": html(f"Y{i}", f"Yield {i}") for i in range(4)}
    drought, bank = f"https://{PERMITTED}/drought", f"https://{DENIED}/loan"
    web = FakeWeb(
        pages={**yields, drought: html("D", "Drought"), bank: html("B", "Bank")},
        results_by_term={"yields": [bank, *yields], "drought": [drought]},
    )
    s = await stage(harness, web, brief=harness.brief(documents_per_round=3))

    candidates = await search(
        s, [Query("crop yields", "en", ("c1",)), Query("drought index", "en", ("c2",))]
    )

    assert drought in {c.url for c in candidates} and len(candidates) == 3
    assert bank not in {c.url for c in candidates}
    assert DENIED in (await s.corpus.denials(harness.project.id))[bank]


async def test_search_failures_retry_then_report_unavailable(harness):
    web = two_page_web()
    web.search_errors = [http_error(503)(None)]  # type: ignore[list-item]
    s = await stage(harness, web)
    assert len(await search(s, [Query("loans", "en", ("c1",))])) == 1
    assert s.ledger.totals.searches == 2

    web.search_always_fails = http_error(503)(None)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailable):
        await search(s, [Query("hitel", "hu", ("c1",))])
    assert len(await unattempted(s, [Query("hitel", "hu", ("c1",))])) == 1  # retried later


def test_queries_need_a_brief_language_code():
    def q(language: str) -> PlannedQuery:
        return PlannedQuery(text="aszály", language=language, criterion_ids=["c1"])

    assert usable(q(" HU "), {"c1"}, {"hu", "en"})
    assert not usable(q("hungary"), {"c1"}, {"hu", "en"})
    assert not usable(q("de"), {"c1"}, {"hu", "en"})
    assert usable(q("de"), {"c1"}, set()) and not usable(q("english"), {"c1"}, set())
    assert not usable(q("hu"), {"c9"}, {"hu"})


async def test_a_rejected_search_is_skipped_but_refused_credentials_stop(harness):
    web = two_page_web()
    web.search_errors = [http_error(400)(None)]  # type: ignore[list-item]
    s = await stage(harness, web)

    candidates = await search(s, [Query("bad", "en", ("c1",)), Query("hitel", "hu", ("c1",))])

    assert {c.url for c in candidates} == {HITEL}
    assert s.ledger.totals.searches == 2
    web.search_errors = [http_error(401)(None)]  # type: ignore[list-item]
    with pytest.raises(ProviderUnavailable):
        await search(s, [Query("loans", "en", ("c1",))])


# --------------------------------------------------------------------------- retention


async def test_retained_documents_keep_original_bytes_and_passages(harness):
    s = await stage(harness)
    await acquire(s)

    async with harness.database.transaction() as session:
        originals = (
            await session.scalars(
                select(SourceDocument).where(SourceDocument.project_id == harness.project.id)
            )
        ).all()
        passages = (
            await session.scalars(
                select(SourcePassage).where(SourcePassage.project_id == harness.project.id)
            )
        ).all()
    assert len(originals) == 2 and all(p.text for p in passages)
    assert all(harness.storage.joinpath(o.location).exists() for o in originals)
    assert await s.corpus.retained_urls(harness.project.id) == {LOANS, HITEL}

    again = await search(await stage(harness), [Query("other", "en", ("c1",))])
    assert again == []  # retained URLs are not candidates again


async def test_a_redirect_to_a_denied_host_retains_nothing(harness):
    start, target = f"https://{PERMITTED}/moved", f"https://{DENIED}/terms"
    web = FakeWeb(
        pages={start: Page("", redirect_to=target), target: html("T", "Rate 3%")},
        results_by_language={"en": [start]},
    )
    s = await stage(harness, web)

    await acquire(s, [Query("terms", "en", ("c1",))])

    assert await s.corpus.retained_urls(harness.project.id) == set()
    assert "redirect hop refused" in (await s.corpus.denials(harness.project.id))[target]


async def test_restriction_markers_and_passage_only_rules(harness):
    held, partial = "https://held.example.gov/a", "https://partial.example.gov/b"
    long_text = "\n".join(f"Sentence {i} about loans." for i in range(400))  # ~10k chars
    web = FakeWeb(
        pages={held: html("H", "Not for reuse. Loans."), partial: Page(long_text, "text/plain")},
        results_by_language={"en": [held, partial]},
    )
    policy = SourcePolicy(
        permitted_hosts=frozenset(),
        rules=(
            SourceRule("held.example.gov", restriction_markers=("not for reuse",)),
            SourceRule("partial.example.gov", full_document=False, max_passage_chars=3000),
        ),
    )
    s = await stage(harness, web, brief=replace(harness.brief(), source_policy=policy))

    await acquire(s, [Query("loans", "en", ("c1",))])

    assert held in await s.corpus.denials(harness.project.id)
    pending = await s.corpus.unextracted(s.brief)
    assert 0 < sum(len(p.text) for p in pending) <= 3000  # the rest is withheld
    async with harness.database.transaction() as session:
        originals = await session.scalar(
            select(SourceDocument.id).where(SourceDocument.project_id == harness.project.id)
        )
    assert originals is None  # passage-only rules never keep the original


# --------------------------------------------------------------------------- extraction


async def test_extraction_links_claims_to_passages_and_drains_the_queue(harness):
    s = await stage(harness)
    await acquire(s)

    summary = await extract(s)

    assert summary.passages == 2 and summary.claims == 2 and summary.links == 2
    assert await s.corpus.unextracted(s.brief) == []
    assert len(await s.corpus.pending_links(harness.project.id)) == 2
    assert (await extract(s)).passages == 0  # nothing re-read


async def test_extraction_batches_are_bounded_by_the_reply_size(harness, other_project):
    model = ScriptedModel({"extractor": extract_each_passage(), "verifier": verify_all()})
    together = await stage(harness, model=model)
    await acquire(together)
    await extract(together)
    (role, request), *_ = model.calls
    assert role == "extractor" and len(request["passages"]) == 2

    # A reply limit below the two-passage request splits it, one passage per call.
    tokens = (len(canonical(request)) - 1) // CHARS_PER_OUTPUT_TOKEN
    model = ScriptedModel({"extractor": extract_each_passage(), "verifier": verify_all()})
    brief = harness.brief(project=other_project)
    split = await stage(harness, model=model, brief=brief, max_output_tokens=tokens)
    await acquire(split)

    assert (await extract(split)).passages == 2
    assert [len(r["passages"]) for _, r in model.calls] == [1, 1]


async def test_invalid_claims_are_rejected_individually(harness):
    def one_bad(request: dict[str, Any]) -> ExtractionChoices:
        value = extract_each_passage()(request)
        assert isinstance(value, ExtractionChoices)
        value.claims[0].references[0].passage_id = "P99"
        return value

    model = ScriptedModel({"extractor": one_bad})
    s = await stage(harness, model=model)
    await acquire(s)

    summary = await extract(s)

    assert (summary.claims, summary.rejected) == (1, 1)
    assert model.count("extractor") == 1  # one valid sibling: no correction


async def test_unusable_extraction_and_oversized_passages_are_skipped(harness):
    model = ScriptedModel({"extractor": invalid_json()})
    s = await stage(harness, model=model)
    await acquire(s)

    summary = await extract(s)

    assert summary.skipped == 2 and model.count("extractor") == 2  # one call + correction
    assert await s.corpus.unextracted(s.brief) == []


async def test_tampered_passage_text_fails_closed(harness):
    s = await stage(harness)
    await acquire(s)
    async with harness.database.transaction() as session:
        await session.execute(
            update(SourcePassage)
            .where(SourcePassage.project_id == harness.project.id)
            .values(text="Loans up to 500 million HUF.")
        )

    with pytest.raises(IntegrityViolation):
        await extract(s)


# --------------------------------------------------------------------------- verification


async def test_verification_settles_every_answered_link(harness):
    s = await stage(harness)
    await acquire(s)
    await extract(s)

    summary = await verify(s)

    assert (summary.verified, summary.rejected) == (2, 0)
    assert await s.corpus.pending_links(harness.project.id) == []


async def test_unsupported_omitted_and_unusable_verdicts(harness):
    def first_only(request: dict[str, Any]) -> Any:
        value = verify_all(supported=False)(request)
        value.verdicts = value.verdicts[:1]  # type: ignore[attr-defined]
        return value

    s = await stage(harness, model=ScriptedModel({"extractor": extract_each_passage()}))
    await acquire(s)
    await extract(s)

    s.caller.model = ScriptedModel({"verifier": first_only})
    summary = await verify(s)
    assert (summary.rejected, summary.unanswered) == (1, 1)
    assert len(await s.corpus.pending_links(harness.project.id)) == 1  # stays pending

    s.caller.model = ScriptedModel({"verifier": invalid_json()})
    assert (await verify(s)).unverifiable == 1
    async with harness.database.transaction() as session:
        statuses = set(
            await session.scalars(
                select(Evidence.verification_status).where(
                    Evidence.project_id == harness.project.id
                )
            )
        )
    assert statuses == {"rejected", "unverifiable"}


async def test_queues_never_cross_projects(harness, other_project):
    s = await stage(harness)
    await acquire(s)
    await extract(s)

    other = await stage(harness, brief=harness.brief(project=other_project))

    assert await other.corpus.unextracted(other.brief) == []
    assert await other.corpus.pending_links(other_project.id) == []
    assert await other.corpus.retained_urls(other_project.id) == set()


async def test_extractor_receives_question_jurisdiction_and_reference_date(harness):
    model = ScriptedModel({"extractor": extract_each_passage(), "verifier": verify_all()})
    s = await stage(harness, model=model)
    await acquire(s)

    await extract(s)

    (_, request), *_ = model.calls
    assert request["question"] == s.brief.question
    assert request["jurisdiction"] == "Hungary"
    assert request["reference_date"] == s.run.reference_date.isoformat()


async def test_candidates_prefer_publishers_without_retained_documents(harness):
    known, fresh = f"https://{PERMITTED}/more", f"https://data.{PERMITTED}/table"
    web = two_page_web()
    web.pages.update({known: html("K", "Known publisher"), fresh: html("F", "New publisher")})
    s = await stage(harness, web, brief=harness.brief(documents_per_round=1))
    await acquire(s)  # retains two documents from stats.example.gov
    web.results_by_term.update({"first": [known], "second": [fresh]})

    candidates = await search(s, [Query("first", "en", ("c1",)), Query("second", "en", ("c2",))])

    assert [c.url for c in candidates] == [fresh]
