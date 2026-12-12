"""Group B: focused follow-up investigations that reuse a parent investigation's
verified knowledge.

All providers are simulated; nothing here is evidence of live model behaviour."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from pipeline_fakes import FakeWeb, ScriptedModel, extract_each_passage, gap_refs, html
from pipeline_harness import PHASE_3, handlers
from pydantic import BaseModel
from sqlalchemy import select
from test_open_web_policy import open_web

from research_engine.agents.evidence import ExtractionChoices
from research_engine.db.models import Claim, Evidence, ResearchRun
from research_engine.pipeline.brief import Brief, Criterion, ParentRef
from research_engine.pipeline.brief_file import load_brief
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.knowledge import Knowledge
from research_engine.pipeline.loop import run
from research_engine.pipeline.schemas import PlannedQuery, ResearchPlan

INTEGRATION = PHASE_3[0]

COMMUNITY = "https://groups.example.org/rules"
FORUM = "https://forum.example.net/sponsors"
POLICY = "https://ads.example.com/policy"
DIRECTORY = "https://directory.example.org/listing"
NEW = "https://creators.example.io/sponsorship"


def parent_web() -> FakeWeb:
    return FakeWeb(
        pages={
            COMMUNITY: html("Rules", "Group rules allow sponsored posts once a month [c1]."),
            FORUM: html("Sponsors", "The forum sells sponsor badges for $50 [c1]."),
            POLICY: html("Policy", "Financial ads need certification [c2]."),
            DIRECTORY: html("Directory", "Listings cost $30 a year [c2]."),
        },
        results_by_term={
            "community channels": [COMMUNITY, FORUM],
            "ad policies": [POLICY, DIRECTORY],
        },
    )


def follow_web() -> FakeWeb:
    web = parent_web()
    web.pages[NEW] = html("Creators", "Creators accept sponsorships from $200 [f1].")
    web.results_by_term["creator sponsorship"] = [NEW, POLICY]  # POLICY is stored already
    return web


def plan_for(*terms: tuple[str, str]):
    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        return ResearchPlan(
            queries=[
                PlannedQuery(text=t, language="en", criterion_ids=[cid], gap_refs=refs)
                for t, cid in terms
                if (refs := gap_refs(request, cid))
            ]
        )

    handler.requests = []  # type: ignore[attr-defined]
    return handler


def reusing_extractor():
    """Reuses every offered verified claim for the follow-up criterion and writes new
    claims only for passages without one."""
    plain = extract_each_passage()

    def handler(request: dict[str, Any]) -> BaseModel:
        handler.requests.append(request)  # type: ignore[attr-defined]
        offered = request.get("verified_claims", [])
        covered = {c["passage"] for c in offered}
        rest = {**request, "passages": [p for p in request["passages"] if p["ref"] not in covered]}
        value = plain(rest)
        assert isinstance(value, ExtractionChoices)
        outcomes = [
            {
                "passage_id": p["ref"],
                "languages": ["en"],
                "material": True,
                "status": "complete",
                "rationale": "reused a verified claim",
            }
            for p in request["passages"]
            if p["ref"] in covered
        ]
        return ExtractionChoices.model_validate(
            {
                **value.model_dump(),
                "reused_claims": [{"ref": c["ref"], "requirement_ids": ["f1"]} for c in offered],
                "passages": [*value.model_dump()["passages"], *outcomes],
            }
        )

    handler.requests = []  # type: ignore[attr-defined]
    return handler


def counting_verifier(seen: list[str]):
    from pipeline_fakes import verify_all

    inner = verify_all()

    def handler(request: dict[str, Any]) -> BaseModel:
        seen.extend(link["claim"] for link in request.get("links", []))
        return inner(request)

    return handler


def parent_brief(harness) -> Brief:
    return replace(
        harness.brief(
            criteria=("Community channels and their rules", "Advertising policies"), max_rounds=1
        ),
        required_languages=("en",),
        source_policy=open_web(),
    )


def follow_brief(parent: Brief, run_id) -> Brief:
    community = parent.criteria[0]
    return replace(
        parent,
        question="Which communities and creators accept sponsorship, and on what terms?",
        criteria=(
            Criterion("f1", "Community and creator sponsorship terms", (criterion_key(community),)),
        ),
        parent=ParentRef(run_id, parent.fingerprint()),
        limits=replace(parent.limits, max_rounds=1),
    )


# --------------------------------------------------------------------------- briefs


def test_fingerprints_of_briefs_without_follow_up_fields_are_unchanged(harness_free_brief):
    brief = harness_free_brief
    old = asdict(brief)
    old["source_policy"] = brief.source_policy.identity()
    del old["parent"]
    del old["programme"]
    for criterion in old["criteria"]:
        del criterion["parents"]
    payload = json.dumps(
        old, sort_keys=True, default=lambda v: sorted(v) if isinstance(v, frozenset) else str(v)
    )
    assert brief.fingerprint() == hashlib.sha256(payload.encode()).hexdigest()


@pytest.fixture
def harness_free_brief() -> Brief:
    import uuid

    from research_engine.pipeline.brief import Limits

    return Brief(
        project_id=uuid.uuid4(),
        question="?",
        criteria=(Criterion("c1", "one"), Criterion("c2", "two")),
        required_languages=("en",),
        jurisdiction=None,
        source_policy=open_web(),
        limits=Limits(max_usd=1, max_active_seconds=60),
    )


def _write(path: Path, value: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(value))
    return path


def test_brief_files_resolve_parents_by_run_id_and_fingerprint(tmp_path: Path):
    import uuid

    from research_engine.config import Configuration

    project, run_id = str(uuid.uuid4()), str(uuid.uuid4())
    base = {
        "project_id": project,
        "question": "Landscape?",
        "criteria": [{"id": "c1", "text": "Communities"}, {"id": "c2", "text": "Policies"}],
        "required_languages": ["en"],
        "sources": {"permitted_hosts": ["a.example"]},
        "limits": {"max_usd": 1, "max_active_seconds": 60},
    }
    parent_file = _write(tmp_path / "parent.yaml", base)
    from test_adapters import ROLES_AGENTS, profile

    config = Configuration(models={"cheap": profile()}, agents=dict.fromkeys(ROLES_AGENTS, "cheap"))
    parent = load_brief(parent_file, config).brief
    follow = {
        **base,
        "question": "Follow-up?",
        "criteria": [{"id": "f1", "text": "Community sponsorship", "parents": ["c1"]}],
        "parent": {"run_id": run_id, "brief_file": "parent.yaml"},
    }
    loaded = load_brief(_write(tmp_path / "follow.yaml", follow), config).brief
    assert loaded.parent == ParentRef(uuid.UUID(run_id), parent.fingerprint())
    assert loaded.criteria[0].parents == (criterion_key(parent.criteria[0]),)
    bad = {**follow, "criteria": [{"id": "f1", "text": "x", "parents": ["c9"]}]}
    with pytest.raises(ConfigError, match="Unknown parent criteria"):
        load_brief(_write(tmp_path / "bad.yaml", bad), config)
    orphan = {**base, "criteria": [{"id": "f1", "text": "x", "parents": ["c1"]}]}
    with pytest.raises(ConfigError, match="need a parent"):
        load_brief(_write(tmp_path / "orphan.yaml", orphan), config)


# --------------------------------------------------------------------------- runs


@INTEGRATION
async def test_a_follow_up_needs_a_finished_parent_run_with_the_same_fingerprint(harness):
    parent = parent_brief(harness)
    model = ScriptedModel(handlers(planner=plan_for(("community channels", "c1"))))
    first = await run(parent, harness.deps(model, parent_web()))
    wrong = replace(follow_brief(parent, first.run_id), parent=ParentRef(first.run_id, "0" * 64))
    with pytest.raises(ConfigError, match="fingerprint"):
        await run(wrong, harness.deps(ScriptedModel(handlers()), follow_web()))


@INTEGRATION
async def test_a_follow_up_reuses_verified_evidence_without_unrelated_work(harness):
    parent = parent_brief(harness)
    parent_model = ScriptedModel(
        handlers(planner=plan_for(("community channels", "c1"), ("ad policies", "c2")))
    )
    first = await run(parent, harness.deps(parent_model, parent_web()))
    assert first.verified_links >= 4
    snapshot = await _evidence_snapshot(harness)

    follow = follow_brief(parent, first.run_id)
    planner = plan_for(("creator sponsorship", "f1"))
    extractor = reusing_extractor()
    verified_claims: list[str] = []
    web = follow_web()
    model = ScriptedModel(
        handlers(planner=planner, extractor=extractor, verifier=counting_verifier(verified_claims))
    )
    second = await run(follow, harness.deps(model, web))

    # Planner background: the parent's findings for the criterion it builds on.
    parent_findings = planner.requests[0]["background"]["parent_findings"]
    assert [p["for"] for p in parent_findings] == ["f1"]

    sent = [p["text"] for r in extractor.requests for p in r["passages"]]
    # Parent-relevant documents and the follow-up's own finds are extracted; the
    # stored POLICY page becomes eligible because the follow-up's search reached it,
    # without fetching it again; DIRECTORY (unrelated, never reached) is not touched.
    assert any("Group rules" in t for t in sent) and any("sponsor badges" in t for t in sent)
    assert any("Creators accept" in t for t in sent) and any("certification" in t for t in sent)
    assert not any("Listings cost" in t for t in sent)
    assert web.fetches.count(POLICY) == 0 and web.fetches.count(NEW) == 1

    # Reuse: the parent's verified c1 claims now serve f1 with their exact links,
    # and the verifier only saw the follow-up's new claims.
    assert all("Creators accept" in c or "certification" in c for c in verified_claims)
    assert not any("Group rules" in c or "sponsor badges" in c for c in verified_claims)
    evidence = await Knowledge(harness.database).evidence(follow)
    texts = {e.claim for e in evidence}
    assert any("Group rules" in t for t in texts) and any("sponsor badges" in t for t in texts)
    async with harness.database.transaction() as session:
        reused = (
            await session.scalars(
                select(Evidence).where(Evidence.provenance.has_key("reused_from"))
            )
        ).all()
        originals = {
            e.id: e
            for e in (
                await session.scalars(
                    select(Evidence).where(
                        Evidence.id.in_(
                            [__import__("uuid").UUID(r.provenance["reused_from"]) for r in reused]
                        )
                    )
                )
            ).all()
        }
        copied_claims = (
            await session.scalars(select(Claim).where(Claim.provenance.has_key("reused_from")))
        ).all()
        follow_run = await session.get(ResearchRun, second.run_id)
    assert len(reused) >= 2 and len(copied_claims) >= 2
    for link in reused:
        original = originals[__import__("uuid").UUID(link.provenance["reused_from"])]
        assert link.verification_status == "verified"
        assert (link.passage_id, link.source_id, link.excerpt, link.stance, link.locator) == (
            original.passage_id,
            original.source_id,
            original.excerpt,
            original.stance,
            original.locator,
        )
        assert link.provenance["verdict"] == original.provenance["verdict"]
        assert link.provenance.get("acquisition_document_id") == original.provenance.get(
            "acquisition_document_id"
        )

    # Separate investigation, cumulative knowledge, parent records untouched.
    assert set(second.criteria) == {"f1"} and second.report_markdown
    assert follow_run is not None and follow_run.settings["parent_run"] == str(first.run_id)
    assert follow_run.settings["criteria"] == {"f1": criterion_key(follow.criteria[0])}
    assert await _evidence_snapshot(harness, only=set(snapshot)) == snapshot
    assert second.spend_usd > 0 and first.run_id != second.run_id


async def _evidence_snapshot(harness, only: set | None = None) -> dict:
    async with harness.database.transaction() as session:
        rows = (await session.scalars(select(Evidence))).all()
    return {
        e.id: (
            e.claim_id,
            e.passage_id,
            e.excerpt,
            e.verification_status,
            json.dumps(e.provenance, sort_keys=True),
        )
        for e in rows
        if only is None or e.id in only
    }
