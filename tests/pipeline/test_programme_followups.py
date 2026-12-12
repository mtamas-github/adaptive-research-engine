"""Targeted corrections after P1–P3: a final assessment when children changed the
programme's evidence after its last assessment, and incremental reintegration of
a child's claim verified on a passage already processed for the programme
criterion.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

from pipeline_fakes import FakeWeb, ScriptedModel, extract_each_passage, html
from pipeline_harness import PHASE_3, handlers, two_page_web
from pydantic import BaseModel
from sqlalchemy import func, select
from test_programme import (
    CHILD_K,
    COMMUNITY,
    TERMS,
    brief,
    model,
    reusing_extractor,
    tasks,
    web,
)

from research_engine.agents.evidence import ExtractionChoices
from research_engine.db.models import Claim, Evidence, ResearchRun, SourcePassage
from research_engine.pipeline.brief import Adoption
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.investigations import derive_coverage
from research_engine.pipeline.knowledge import Knowledge, signature
from research_engine.pipeline.loop import run

INTEGRATION = PHASE_3[0]
PRICE = 10.0  # USD per million tokens
# Authorised children run first. The child's verification is cheap; the
# programme's own verification then reports 130,000 tokens ($1.30 of the $1.50
# research share), so no assessment of the programme fits afterwards.
VERIFIER_TOKENS = 130_000
ASSESSOR_OUTPUT_PRICE = 60.0


def shared_web() -> FakeWeb:
    """The child's search reaches the page the programme already processed for c1."""
    w = web()
    w.pages[COMMUNITY] = html(
        "Rules", "Group rules allow sponsored posts once a month for $40 [c1] [k1]."
    )
    w.results_by_term[TERMS["k1"]] = [COMMUNITY]
    return w


def labelled_extractor(reuse: str = "Creator view"):
    """The child writes its own claim (reading differently from the programme's);
    the programme reuses offered child claims."""
    inner = reusing_extractor(reuse=reuse)
    plain = extract_each_passage()

    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        if "k1" in [c["id"] for c in request.get("criteria", [])]:
            value = plain(request)
            assert isinstance(value, ExtractionChoices)
            data = value.model_dump()
            for claim in data["claims"]:
                claim["text"] = claim["text"].replace("Claim:", "Creator view:")
            return ExtractionChoices.model_validate(data)
        return inner(request)

    handler.requests = []  # type: ignore[attr-defined]
    return handler


@INTEGRATION
async def test_a_child_claim_on_an_already_processed_passage_reaches_the_programme(harness):
    seen: list[str] = []
    # An earlier execution of the same programme, before the child was authorised,
    # processed the shared page for c1 (children run first within an execution).
    await run(brief(harness), harness.deps(model(seen), shared_web()))
    extractor = labelled_extractor()
    b = brief(harness, CHILD_K)
    await run(b, harness.deps(model(seen, extractor=extractor), shared_web()))

    async with harness.database.transaction() as session:
        child_claim = await session.scalar(
            select(Claim).where(
                Claim.text.like("Creator view:%"), ~Claim.provenance.has_key("reused_from")
            )
        )
        assert child_claim is not None  # the child verified its own claim on that passage
        copies = list(
            await session.scalars(
                select(Claim).where(Claim.provenance["reused_from"].astext == str(child_claim.id))
            )
        )
    # The programme was offered the child's claim and reused it, unverified again,
    # with the original verified evidence links.
    assert len(copies) == 1
    assert seen.count(child_claim.text) == 1
    async with harness.database.transaction() as session:
        original = {
            (e.passage_id, e.verification_status)
            for e in await session.scalars(
                select(Evidence).where(Evidence.claim_id == child_claim.id)
            )
        }
        copied = {
            (e.passage_id, e.verification_status)
            for e in await session.scalars(
                select(Evidence).where(Evidence.claim_id == copies[0].id)
            )
        }
        programme_claims = await session.scalar(
            select(func.count()).where(Claim.text.like("Claim: Group rules%"))
        )
    assert copied == original and all(s == "verified" for _, s in copied)
    assert programme_claims == 1  # the re-offer kept no new claim from the passage
    offers = [
        r
        for r in extractor.requests
        if r.get("verified_claims") and [c["id"] for c in r["criteria"]] == ["c1"]
    ]
    assert len(offers) == 1 and len(offers[0]["passages"]) == 1

    # Idempotent: a later execution makes the same offer again nowhere.
    later = labelled_extractor()
    await run(b, harness.deps(model(extractor=later), shared_web()))
    assert not any(r.get("verified_claims") for r in later.requests)


@INTEGRATION
async def test_a_declined_child_claim_is_recorded_and_not_offered_again(harness):
    extractor = labelled_extractor(reuse="no claim matches this")
    b = brief(harness, CHILD_K)
    await run(b, harness.deps(model(extractor=extractor), shared_web()))
    async with harness.database.transaction() as session:
        child_claim = await session.scalar(select(Claim).where(Claim.text.like("Creator view:%")))
        assert child_claim is not None
        copies = await session.scalar(
            select(func.count()).where(
                Claim.provenance["reused_from"].astext == str(child_claim.id)
            )
        )
        passage = await session.scalar(
            select(SourcePassage)
            .join(Evidence, Evidence.passage_id == SourcePassage.id)
            .where(Evidence.claim_id == child_claim.id)
        )
    assert copies == 0  # relevance stays the extractor's decision
    assert passage is not None
    assert any(str(child_claim.id) in v for v in passage.provenance["reuse_offered"].values())
    later = labelled_extractor(reuse="no claim matches this")
    await run(b, harness.deps(model(extractor=later), shared_web()))
    assert not any(r.get("verified_claims") for r in later.requests)


# --------------------------------------------------------------------------- final assessment


@INTEGRATION
async def test_child_findings_are_assessed_in_the_round_that_ran_the_child(harness):
    """Authorised children run at the start of the round, before the programme's own
    work. The programme criteria they inform are reassessed before the programme
    plans, so its planner sees what the child established; the round's assessment
    then covers everything and coverage is current."""
    scripted, w = model(), web()
    b = brief(harness, CHILD_K, max_rounds=1)
    outcome = await run(b, harness.deps(scripted, w))

    knowledge = Knowledge(harness.database)
    latest = await knowledge.latest_assessment(b)
    evidence = await knowledge.evidence(b)
    assert latest is not None and latest.signature == signature(evidence)
    assert all(not s.stale for s in outcome.criteria.values())
    assert outcome.coverage != "stale"
    roles = [role for role, _ in scripted.calls]
    programme = [
        role for role, r in scripted.calls if "c1" in [c["id"] for c in r.get("criteria", [])]
    ]
    assert programme.count("assessor") == 2 and programme.count("planner") == 1
    calls = [(role, r) for role, r in scripted.calls if role in {"assessor", "planner"}]
    calls = [(role, r) for role, r in calls if "c1" in [c["id"] for c in r["criteria"]]]
    # The refresh, before planning, covers only the criteria the child informs.
    assert [role for role, _ in calls][:2] == ["assessor", "planner"]
    assert [c["id"] for c in calls[0][1]["criteria"]] == ["c1"] and len(b.criteria) > 1
    # The programme's planner sees what the child searched, established and left open.
    research = calls[1][1]["investigations"][0]["research"]
    assert any(line.startswith(TERMS["k1"]) for line in research["searched"])
    assert research["criteria"][0]["state"] in {"answered", "partial", "unanswered"}
    assert "established" in research["criteria"][0]
    # The child (k1) researched before the programme planned anything.
    first_programme_plan = next(
        i
        for i, (role, r) in enumerate(scripted.calls)
        if role == "planner" and "c1" in [c["id"] for c in r["criteria"]]
    )
    assert "planner" in roles[:first_programme_plan] and (TERMS["k1"], "en") in w.searches


@INTEGRATION
async def test_coverage_is_marked_stale_when_the_final_assessment_does_not_fit(harness):
    # The research share runs out after the child's findings were reintegrated and
    # before the programme could assess them; the final assessment does not fit
    # either. The report reserve is not used for it, and the report is still written.
    scripted = model()
    scripted.tokens_by_role = {"verifier": [(1_000, 200), (VERIFIER_TOKENS, 0), (1_000, 200)]}
    b = brief(harness, replace(CHILD_K, max_usd=Decimal("1")), max_rounds=1)
    expensive = {"assessor": {"output_per_million": ASSESSOR_OUTPUT_PRICE}}
    outcome = await run(b, harness.deps(scripted, web(), price=PRICE, profiles=expensive))
    knowledge = Knowledge(harness.database)
    latest = await knowledge.latest_assessment(b)
    if latest is not None and latest.signature == signature(await knowledge.evidence(b)):
        raise AssertionError("the scenario did not leave the assessment behind the evidence")
    assert outcome.coverage == "stale"
    assert "overall: stale" in outcome.report_markdown
    roles = [role for role, _ in scripted.calls]
    programme = [
        role for role, r in scripted.calls if "c1" in [c["id"] for c in r.get("criteria", [])]
    ]
    # Only the refresh after the child fitted; the round's assessment did not.
    assert roles[-1] == "writer" and programme.count("assessor") <= 1
    assert outcome.spend_usd <= b.limits.max_usd


# --------------------------------------------------------------------------- duplicates


async def roots_serving(harness, key: str) -> list[str]:
    """The original claim behind each claim serving ``key`` (following reuse)."""
    async with harness.database.transaction() as session:
        claims = list(await session.scalars(select(Claim)))
    parent = {str(c.id): c.provenance.get("reused_from") for c in claims}

    def root(claim_id: str) -> str:
        while parent.get(claim_id):
            claim_id = parent[claim_id]
        return claim_id

    return [root(str(c.id)) for c in claims if key in c.provenance.get("criterion_keys", ())]


@INTEGRATION
async def test_a_child_copy_of_a_programme_claim_is_not_copied_back(harness):
    """The child reuses the programme's own verified claim; reintegration must not copy
    that copy back into the criterion the original already serves."""
    b = brief(harness, CHILD_K)
    # The child's search reaches the programme's page and reuses its "$40" claim.
    await run(b, harness.deps(model(extractor=reusing_extractor(reuse="$40")), shared_web()))
    c1 = await roots_serving(harness, criterion_key(b.criteria[0]))
    async with harness.database.transaction() as session:
        child_copies = await session.scalar(
            select(func.count()).where(
                Claim.provenance.has_key("reused_from"), Claim.text.like("%$40%")
            )
        )
    assert child_copies  # the scenario: the child did reuse the programme's claim
    assert c1
    assert len(c1) == len(set(c1)), "a programme criterion holds two copies of one fact"


# --------------------------------------------------------------------------- adoption


@INTEGRATION
async def test_an_adopted_child_carries_its_assessed_coverage(harness):
    """Adoption records the child's coverage from its newest stored assessment, so the
    programme's assessor and summary do not see a finished child as not assessed."""
    old_brief = harness.brief(max_rounds=1)
    await run(old_brief, harness.deps(ScriptedModel(handlers()), two_page_web()))
    knowledge = Knowledge(harness.database)
    latest = await knowledge.latest_assessment(old_brief)
    assert latest is not None
    expected = derive_coverage(latest.states)
    async with harness.database.transaction() as session:
        old = await session.scalar(select(ResearchRun).order_by(ResearchRun.started_at))
        assert old is not None
    adoption = Adoption(
        run_id=old.id,
        fingerprint=old_brief.fingerprint(),
        role="child",
        question=old_brief.question,
        criteria=old_brief.criteria,
        jurisdiction=old_brief.jurisdiction,
        languages=old_brief.required_languages,
    )
    b = brief(harness, max_rounds=1)
    b = replace(b, programme=replace(b.programme, adopt=(adoption,)))
    await run(b, harness.deps(model(), web()))
    _, kids = await tasks(harness, b)
    assert expected != "not_assessed"
    assert [k.provenance.get("coverage") for k in kids] == [expected]
