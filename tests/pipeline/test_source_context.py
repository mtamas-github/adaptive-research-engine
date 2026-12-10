"""Document metadata and structural context reach extraction and verification.

Real database; only the model, search and fetch boundaries are fakes. The scripted
extractor and verifier below follow the prompt rules mechanically so the plumbing
can be checked. They are not evidence of how a live model will judge.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from pipeline_fakes import FakeWeb, Page, ScriptedModel
from pipeline_harness import PERMITTED, Harness
from sqlalchemy import select
from test_stages import stage

from research_engine.agents.evidence import ExtractionChoices, VerificationChoices
from research_engine.db.models import AcquisitionDocument, Evidence, Source, SourcePassage
from research_engine.db.session import Database
from research_engine.pipeline.caller import canonical
from research_engine.pipeline.context import source_context
from research_engine.pipeline.corpus import Corpus, digest
from research_engine.pipeline.discovery import Candidate, Query
from research_engine.pipeline.extract import CHARS_PER_OUTPUT_TOKEN, extract
from research_engine.pipeline.retain import retain
from research_engine.pipeline.verify import verify
from research_engine.services.retrieval import extract_text

pytestmark = pytest.mark.integration

TABLES = f"https://{PERMITTED}/tables"
OTHER = f"https://{PERMITTED}/tables-copy"
QUERY = Query("tables", "en", ("c1",))
UNIT = "Első tábla: éves érték [kg/egység]"
HEADER = "Év | Alma | Körte"


def tables_html() -> str:
    """Two tables with different units, long enough to cross passage boundaries."""
    nav = "".join(f"<li><a href='#'>Kapcsolódó kiadvány {i}</a></li>" for i in range(60))
    first = "".join(
        f"<tr><th>{y}</th><td>{y % 97 * 11}</td><td>{y % 89 * 13}</td></tr>"
        for y in range(1900, 2026)
    )
    blocks = "".join(
        f"<tr><td colspan='3'>{label}</td></tr>"
        + "".join(
            f"<tr><th>{y}</th><td>{y % 7}</td><td>{y % 5}</td></tr>" for y in range(1900, 2026)
        )
        for label in ("Terület, ezer hektár", "Hozam, kg/hektár")
    )
    return (
        "<html><head><title>Példa táblák</title>"
        "<meta property='og:site_name' content='Példa Hivatal'></head><body>"
        f"<nav><h2>Menü</h2><ul>{nav}</ul></nav>"
        f"<h1>{UNIT}</h1><p>Leírás a tábláról.</p>"
        f"<table><thead><tr><th>Év</th><th>Alma</th><th>Körte</th></tr></thead><tbody>{first}"
        "</tbody></table><h1>Második tábla: mérések</h1>"
        "<table><caption>Mérések [tonna]</caption><tr><th>Év</th><th>Szőlő</th><th>Szilva</th></tr>"
        f"{blocks}</table></body></html>"
    )


def legacy_page(content_type: str = "text/html; charset=ISO-8859-2") -> Page:
    return Page(tables_html(), content_type=content_type, encoding="iso-8859-2")


def web(*urls: str, page: Page | None = None) -> FakeWeb:
    return FakeWeb(
        pages={url: page or legacy_page() for url in urls},
        results_by_language={"en": list(urls), "hu": list(urls)},
    )


def extract_with_context(request: dict[str, Any]) -> ExtractionChoices:
    """One claim per passage, citing it and every context item listed for it."""
    ids = [c["id"] for c in request["criteria"]]
    return ExtractionChoices.model_validate(
        {
            "claims": [
                {
                    "text": f"Figures at {p['locator']}",
                    "kind": "direct",
                    "requirement_ids": ids[:1],
                    "applicable_jurisdictions": [],
                    "legal_origin": None,
                    "time_period": None,
                    "units": None,
                    "denominator": None,
                    "references": [{"passage_id": p["ref"], "stance": "supporting"}],
                    "context_refs": p["context"],
                }
                for p in request["passages"]
            ],
            "passages": [
                {
                    "passage_id": p["ref"],
                    "languages": ["hu"],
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


def verdict(link: dict[str, Any], supported: bool, context: list[str]) -> dict[str, Any]:
    return {
        "supported": supported,
        "jurisdiction_matches": True,
        "scope_matches": True,
        "time_matches": True,
        "original_source": True,
        "rationale": "Fixture verdict",
        "evidence_id": link["ref"],
        "applicable_jurisdictions": [],
        "context_refs": context,
    }


def verify_needing(needed: str):  # type: ignore[no-untyped-def]
    """Supported only when ``needed`` is in the passage or its listed context."""

    def handler(request: dict[str, Any]) -> VerificationChoices:
        texts = {c["ref"]: c["text"] for c in request["context"]}
        verdicts = []
        for link in request["links"]:
            relied = [c for c in link["context"] if needed in texts[c]]
            verdicts.append(verdict(link, needed in link["passage"] or bool(relied), relied))
        return VerificationChoices.model_validate({"verdicts": verdicts})

    return handler


async def stored_passages(harness: Harness, document_id: uuid.UUID) -> list[SourcePassage]:
    async with harness.database.transaction() as session:
        return list(
            await session.scalars(
                select(SourcePassage)
                .where(SourcePassage.acquisition_document_id == document_id)
                .order_by(SourcePassage.start_offset)
            )
        )


async def documents(harness: Harness) -> list[tuple[AcquisitionDocument, Source]]:
    async with harness.database.transaction() as session:
        return [
            (d, s)
            for d, s in (
                await session.execute(
                    select(AcquisitionDocument, Source)
                    .join(Source, Source.id == AcquisitionDocument.source_id)
                    .where(AcquisitionDocument.project_id == harness.project.id)
                    .order_by(AcquisitionDocument.created_at)
                )
            ).all()
        ]


# --------------------------------------------------------------------------- retention


async def test_retention_decodes_the_declared_encoding_and_records_what_it_read(harness):
    s = await stage(harness, web(TABLES))
    await retain(s, [Candidate(TABLES, "Search result title", QUERY)])

    [(document, source)] = await documents(harness)
    assert source.title == "Példa táblák" and source.provenance["title_basis"] == "document"
    metadata = document.provenance["document_metadata"]
    assert metadata["search_title"] == "Search result title"
    assert metadata["publisher"] == "Példa Hivatal"
    decoding = document.provenance["decoding"]
    assert (decoding["encoding"], decoding["basis"], decoding["degraded"]) == (
        "iso8859-2",
        "http_header",
        False,
    )
    assert document.provenance["structure"]["spans"]
    text = "".join(p.text or "" for p in await stored_passages(harness, document.id))
    assert UNIT in text and HEADER in text and "Hozam, kg/hektár" in text
    assert "�" not in text


async def test_undeclared_legacy_bytes_are_recorded_as_degraded(harness):
    model = ScriptedModel({"extractor": extract_with_context})
    s = await stage(harness, web(TABLES, page=legacy_page("text/html")), model)
    await retain(s, [Candidate(TABLES, "Search result title", QUERY)])

    [(document, source)] = await documents(harness)
    decoding = document.provenance["decoding"]
    assert decoding["basis"] == "utf8_fallback" and decoding["degraded"]
    assert decoding["replacements"] > 0 and decoding["problems"]
    # The damaged document title is not preferred over the search result's.
    assert source.title == "Search result title"
    assert source.provenance["title_basis"] == "search"

    await extract(s)
    [block] = model.calls[0][1]["documents"]
    assert block["title_basis"] == "search_result"
    # Body passages carry most of the damage; the rest was in <title> and <meta>.
    assert 0 < block["text_quality"]["replacement_characters"] <= decoding["replacements"]
    assert "degraded" in block["text_quality"]["decoding"]


# --------------------------------------------------------------------------- context


async def test_extraction_and_verification_receive_document_and_table_context(harness):
    model = ScriptedModel({"extractor": extract_with_context, "verifier": verify_needing(HEADER)})
    s = await stage(harness, web(TABLES), model)
    await retain(s, [Candidate(TABLES, "Search result title", QUERY)])
    [(document, _)] = await documents(harness)
    passages = await stored_passages(harness, document.id)
    full = "".join(p.text or "" for p in passages)
    assert len(passages) >= 3

    await extract(s)
    extraction = [r for role, r in model.calls if role == "extractor"]
    blocks = {d["ref"]: d for r in extraction for d in r["documents"]}
    assert {(d["url"], d["title"], d["title_basis"], d["publisher"]) for d in blocks.values()} == {
        (TABLES, "Példa táblák", "document", "Példa Hivatal")
    }
    by_locator = {p.locator: p for p in passages}
    continuation = 0
    for request in extraction:
        context = {c["ref"]: c for c in request["context"]}
        for sent in request["passages"]:
            stored = by_locator[sent["locator"]]
            assert sent["text"] == stored.text  # the passage itself is never altered
            for ref in sent["context"]:
                item = context[ref]
                origins = item["origin"].split("; ")
                assert all(o in by_locator and o != sent["locator"] for o in origins)
                first = by_locator[origins[0]].start_offset
                assert item["text"] in full[first:]  # an exact quotation of its origin
                assert item["text"] not in sent["text"]
            texts = [context[r]["text"] for r in sent["context"]]
            if stored.start_offset > full.index(HEADER) + len(HEADER):
                continuation += 1
                assert any(t in {HEADER, "Év | Szőlő | Szilva"} for t in texts)
                assert not {HEADER, "Év | Szőlő | Szilva"} <= set(texts)  # one table only
    assert continuation >= 1

    # Every evidence link names the passages its context was quoted from.
    async with harness.database.transaction() as session:
        links = list(
            await session.scalars(select(Evidence).where(Evidence.project_id == harness.project.id))
        )
    with_context = [e for e in links if e.provenance.get("context")]
    assert with_context
    for link in with_context:
        for record in link.provenance["context"]:
            assert record["acquisition_document_id"] == str(document.id)
            assert str(link.passage_id) not in record["passage_ids"]
            quoted = full[record["start"] : record["end"]]
            assert record["text_sha256"] == digest(quoted)
        assert link.excerpt == by_locator[link.locator].text

    await verify(s)
    verification = [r for role, r in model.calls if role == "verifier"]
    assert verification and all(r["documents"] for r in verification)
    async with harness.database.transaction() as session:
        settled = {
            e.locator: e
            for e in await session.scalars(
                select(Evidence).where(Evidence.project_id == harness.project.id)
            )
        }
    header_offset, second = full.index(HEADER), full.index("Második tábla")
    outcomes = []
    for locator, link in settled.items():
        start = by_locator[locator].start_offset
        if start > second:
            # The second table's passages are never given the first table's headings.
            outcomes.append("second")
            assert link.verification_status == "rejected"
        elif start > header_offset + len(HEADER):
            outcomes.append("continuation")
            # Inside the first table, below its column headings: verified on context.
            assert link.verification_status == "verified"
            relied = link.provenance["verdict"]["context_relied_on"]
            assert [r["kind"] for r in relied] == ["table_header"]
            assert relied[0]["passage_ids"] and str(link.passage_id) not in relied[0]["passage_ids"]
        elif HEADER in link.excerpt:
            outcomes.append("own")
            assert link.verification_status == "verified"  # the passage holds them itself
            assert not link.provenance["verdict"].get("context_relied_on")
    assert {"second", "continuation", "own"} <= set(outcomes)


async def test_claims_and_verdicts_cannot_use_context_they_were_not_given(harness):
    def foreign_context(request: dict[str, Any]) -> ExtractionChoices:
        value = extract_with_context(request)
        by_document = {p["ref"]: p["document"] for p in request["passages"]}
        foreign = [c["ref"] for c in request["context"]]
        for claim in value.claims:
            own = by_document[claim.references[0].passage_id]
            claim.context_refs = [c["ref"] for c in request["context"] if c["document"] != own] or [
                "C999"
            ]
        assert foreign
        return value

    model = ScriptedModel({"extractor": foreign_context})
    s = await stage(harness, web(TABLES, OTHER), model)
    await retain(s, [Candidate(TABLES, "A", QUERY), Candidate(OTHER, "B", QUERY)])
    passages = await s.corpus.unextracted(s.brief)
    summary = await extract(s)
    # Every claim is invalid, so after one correction each batch is skipped unused.
    assert summary.claims == 0 and summary.skipped == len(passages)
    corrections = [r for _, r in model.calls if "correction" in r]
    assert corrections and all(
        "not from the document of a cited passage" in " ".join(r["correction"]["rejected"])
        or "unknown context labels" in " ".join(r["correction"]["rejected"])
        for r in corrections
    )

    def stray_verdicts(request: dict[str, Any]) -> VerificationChoices:
        others = [c["ref"] for c in request["context"]]
        return VerificationChoices.model_validate(
            {
                "verdicts": [
                    verdict(
                        link, True, [c for c in others if c not in link["context"]][:1] or ["C999"]
                    )
                    for link in request["links"]
                ]
            }
        )

    model = ScriptedModel({"extractor": extract_with_context, "verifier": stray_verdicts})
    s2 = await stage(harness, web(TABLES, OTHER), model, brief=s.brief)
    async with harness.database.transaction() as session:
        for row in await session.scalars(
            select(SourcePassage).where(SourcePassage.project_id == harness.project.id)
        ):
            row.provenance = {"retention": row.provenance["retention"]}  # extract again
    await extract(s2)
    summary = await verify(s2)
    assert summary.verified == 0 and summary.unverifiable > 0


async def test_without_structure_the_needed_context_is_absent_and_the_claim_fails(harness):
    """A document retained before structure was recorded gets metadata only."""
    corpus = Corpus(harness.database, harness.storage)
    model = ScriptedModel({"extractor": extract_with_context, "verifier": verify_needing(HEADER)})
    s = await stage(harness, web(TABLES), model)
    raw = tables_html().encode("iso-8859-2")
    await corpus.retain(
        s.run,
        TABLES,
        "Search result title",
        raw,
        extract_text(raw),
        s.brief.source_policy.rules[0] if s.brief.source_policy.rules else _permitted_rule(),
    )
    await extract(s)
    request = model.calls[0][1]
    assert request["context"] == [] and all(p["context"] == [] for p in request["passages"])
    [block] = request["documents"]
    assert block["title_basis"] == "search_result" and block["text_quality"]["decoding"] == (
        "not recorded"
    )
    await verify(s)
    async with harness.database.transaction() as session:
        statuses = [
            (e.excerpt, e.verification_status)
            for e in await session.scalars(
                select(Evidence).where(Evidence.project_id == harness.project.id)
            )
        ]
    assert any(status == "rejected" and HEADER not in text for text, status in statuses)
    assert all(status == "verified" for text, status in statuses if HEADER in text)


def _permitted_rule():  # type: ignore[no-untyped-def]
    from research_engine.pipeline.brief import SourceRule

    return SourceRule(PERMITTED)


async def test_historical_versions_evidence_and_hashes_are_untouched(harness):
    corpus = Corpus(harness.database, harness.storage)
    model = ScriptedModel({"extractor": extract_with_context, "verifier": verify_needing(HEADER)})
    s = await stage(harness, web(TABLES), model)
    raw = tables_html().encode("iso-8859-2")
    legacy = raw.decode("utf-8", errors="replace")  # how the bytes were read before
    from bs4 import BeautifulSoup

    old_text = BeautifulSoup(legacy, "html.parser").get_text(" ", strip=True)
    await corpus.retain(s.run, TABLES, "Search result title", raw, old_text, _permitted_rule())
    await extract(s)
    await verify(s)

    def snapshot(rows):  # type: ignore[no-untyped-def]
        return sorted(
            (str(r.id), r.content_hash, r.text, r.start_offset, r.end_offset, r.provenance)
            for r in rows
        )

    [(old, source)] = await documents(harness)
    before_passages = snapshot(await stored_passages(harness, old.id))
    async with harness.database.transaction() as session:
        before_evidence = sorted(
            (str(e.id), e.excerpt, e.verification_status, e.provenance)
            for e in await session.scalars(select(Evidence))
            if e.project_id == harness.project.id
        )
    assert all(digest(t) == h for _, h, t, *_ in before_passages)

    # The same bytes, read the corrected way, become a new document version.
    await retain(s, [Candidate(TABLES, "Search result title", QUERY)])
    await extract(s)
    await verify(s)

    versions = await documents(harness)
    assert [d.id for d, _ in versions][0] == old.id and len(versions) == 2
    new = versions[1][0]
    assert new.raw_content_hash == old.raw_content_hash and new.policy_hash != old.policy_hash
    assert snapshot(await stored_passages(harness, old.id)) == before_passages
    async with harness.database.transaction() as session:
        after = {
            str(e.id): (e.excerpt, e.verification_status, e.provenance)
            for e in await session.scalars(select(Evidence))
            if e.project_id == harness.project.id
        }
        kept = await session.get(Source, source.id)
    assert all(after[i] == (x, v, p) for i, x, v, p in before_evidence)
    assert kept is not None and kept.title == "Search result title"  # historical row unchanged
    # Context for the new version never quotes the old one.
    new_ids = {str(p.id) for p in await stored_passages(harness, new.id)}
    for _, _, provenance in after.values():
        for record in provenance.get("context", []):
            assert set(record["passage_ids"]) <= new_ids


async def test_requests_with_context_stay_within_the_reply_limit(harness):
    model = ScriptedModel({"extractor": extract_with_context})
    tokens = 2_000
    s = await stage(harness, web(TABLES), model, max_output_tokens=tokens)
    await retain(s, [Candidate(TABLES, "Search result title", QUERY)])
    summary = await extract(s)
    limit = tokens * CHARS_PER_OUTPUT_TOKEN
    sizes = [len(canonical(r)) for role, r in model.calls if role == "extractor"]
    assert sizes and max(sizes) <= limit
    assert summary.passages + summary.skipped == len(
        await stored_passages(harness, (await documents(harness))[0][0].id)
    )


# --------------------------------------------------------------------------- retained M3 data

M3_DATABASE = os.environ.get("ARE_M3_DATABASE_URL")
M3_PROJECT = uuid.UUID("89ce902f-1a43-452d-9697-2f4627027108")


@pytest.mark.skipif(not M3_DATABASE, reason="ARE_M3_DATABASE_URL names the M3 attempt 5 database")
async def test_retained_m3_passages_get_metadata_but_no_invented_context():
    """Read-only: the attempt 5 KSH passages, retained before these corrections."""
    assert M3_DATABASE is not None
    db = Database(M3_DATABASE)
    try:
        async with db.transaction() as session:
            rows = list(
                await session.execute(
                    select(SourcePassage, Source.canonical_url)
                    .join(Source, Source.id == SourcePassage.source_id)
                    .join(
                        AcquisitionDocument,
                        AcquisitionDocument.id == SourcePassage.acquisition_document_id,
                    )
                    .where(
                        SourcePassage.project_id == M3_PROJECT,
                        Source.canonical_url.like("%stadat_files/mez/hu/mez00%"),
                        # Attempt 5's versions; later re-retrievals record a text method.
                        ~AcquisitionDocument.provenance.has_key("text_method"),
                    )
                )
            )
        assert rows
        assert all(digest(p.text) == p.content_hash for p, _ in rows if p.text is not None)
        found = await source_context(db, M3_PROJECT, [p.id for p, _ in rows])
        assert found.context == {}  # no structure was recorded, so none is invented
        for info in found.documents.values():
            assert info.title_basis == "search_result" and info.decoding == "not recorded"
            assert info.replacement_characters > 0
        wire = found.wire([p.id for p, _ in rows])
        assert wire.context == [] and {b["url"] for b in wire.blocks} == {u for _, u in rows}
    finally:
        await db.close()
