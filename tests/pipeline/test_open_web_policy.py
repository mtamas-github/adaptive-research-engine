"""The explicitly enabled open-web default source policy, and policy-scoped denials."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pipeline_fakes import FakeWeb, Page, html
from pipeline_harness import DENIED, PERMITTED, Harness, profile
from sqlalchemy import select
from test_stages import acquire, stage

from research_engine.acquisition_config import AcquisitionConfig, SourcePermission
from research_engine.config import Configuration
from research_engine.db.models import AcquisitionDocument, AuditEvent, SourceDocument
from research_engine.pipeline.boundary import FetchedPage
from research_engine.pipeline.brief import SourcePolicy
from research_engine.pipeline.brief_file import load_brief
from research_engine.pipeline.discovery import Candidate, Query, known_candidates
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.follow import offers
from research_engine.pipeline.policy import (
    UNREVIEWED,
    decide,
    decide_chain,
    policy_digest,
    policy_from_config,
)
from research_engine.pipeline.retain import retain

NEW = "https://newsite.example.org"
QUERY = Query("pricing", "en", ("c1",))
ROLES_AGENTS = ("researcher", "extractor", "verifier", "analyst", "synthesis")


def permission(domain: str, **values: object) -> SourcePermission:
    return SourcePermission(domain=domain, permission_basis="Reviewed fixture", **values)  # type: ignore[arg-type]


def default(**values: object) -> SourcePermission:
    return permission("*", **{"passages": True, "max_passage_chars": 4000, **values})


PERMISSIONS = [
    permission("docs.example.gov", passages=True, path_prefixes=["/policies/"]),
    permission("pending.example.org", passages=True, review_status="pending"),
    permission("noretain.example.org"),
    permission("stats.example.gov", passages=True, excluded_url_substrings=["/private"]),
]


def open_web(*extra: SourcePermission, denied: frozenset[str] = frozenset()) -> SourcePolicy:
    config = AcquisitionConfig(permissions=[*PERMISSIONS, *(extra or (default(),))])
    return policy_from_config(config, denied, open_web_default=True)


# --------------------------------------------------------------------------- opt-in


def test_a_star_rule_does_nothing_without_explicit_opt_in():
    with_star = policy_from_config(
        AcquisitionConfig(permissions=[*PERMISSIONS, default()]), frozenset()
    )
    without = policy_from_config(AcquisitionConfig(permissions=PERMISSIONS), frozenset())
    assert with_star.default is None
    assert UNREVIEWED in decide(with_star, f"{NEW}/pricing").reason
    assert policy_digest(with_star) == policy_digest(without)  # historical digests unchanged
    assert "default" not in with_star.identity()


def test_opt_in_admits_unnamed_hosts_for_passages_only():
    decision = decide(open_web(), f"{NEW}/pricing")
    assert decision.permitted and decision.rule is not None
    assert decision.rule.domain == "*" and not decision.rule.full_document
    assert decision.rule.max_passage_chars == 4000
    assert policy_digest(open_web()) != policy_digest(open_web(default(max_passage_chars=2000)))


@pytest.mark.parametrize(
    ("star", "problem"),
    [
        (None, "exactly one"),
        (default(full_document=True, license_urls=["https://example.org/l"]), "whole documents"),
        (default(redistribution=True), "redistribution"),
        (default(authority="primary"), "evidential authority"),
        (default(review_status="pending"), "reviewed"),
        (default(max_passage_chars=20000), "limited"),
        (permission("*", passages=False), "passages"),
    ],
)
def test_an_unsafe_default_permission_is_refused(star: SourcePermission | None, problem: str):
    permissions = [*PERMISSIONS, *([star] if star else [])]
    with pytest.raises(ConfigError, match=problem):
        policy_from_config(AcquisitionConfig(permissions=permissions), frozenset(), True)


def test_the_brief_flag_enables_the_default(tmp_path: Path):
    config = Configuration(models={"cheap": profile()}, agents=dict.fromkeys(ROLES_AGENTS, "cheap"))
    reviewed = tmp_path / "project.yaml"
    reviewed.write_text(
        "acquisition_permissions:\n"
        "- {domain: '*', passages: true, max_passage_chars: 3000, permission_basis: reviewed}\n"
    )
    text = (
        Path("config/pipeline-brief.example.yaml")
        .read_text()
        .replace("permitted_hosts: []", f"permissions_file: {reviewed}\n  permitted_hosts: []")
    )
    path = tmp_path / "brief.yaml"
    path.write_text(text)
    assert load_brief(path, config).brief.source_policy.default is None
    path.write_text(
        text.replace(
            "use_acquisition_permissions: true",
            "use_acquisition_permissions: true\n  open_web_default: true",
        )
    )
    assert load_brief(path, config).brief.source_policy.default is not None


# --------------------------------------------------------------------------- precedence


def test_denials_and_specific_rules_take_precedence():
    policy = open_web(denied=frozenset({"blocked.example.net"}))
    assert "denied host" in decide(policy, "https://blocked.example.net/a").reason
    # A specific rule decides its own host; the default never widens it.
    assert decide(policy, "https://docs.example.gov/policies/ads").permitted
    assert not decide(policy, "https://docs.example.gov/other").permitted
    assert not decide(policy, "https://stats.example.gov/private/x").permitted
    # Unreviewed or no-retention permissions deny their host instead of falling through.
    assert "denied host" in decide(policy, "https://pending.example.org/a").reason
    assert "denied host" in decide(policy, "https://noretain.example.org/a").reason


def test_the_default_refuses_account_areas_but_not_similar_words():
    policy = open_web(default(excluded_url_substrings=["/members/"]))
    for path in ("/login", "/account/orders", "/en/checkout", "/wp-login.php", "/members/x"):
        assert not decide(policy, f"{NEW}{path}").permitted, path
    for path in ("/accountants", "/pricing", "/blog/how-to-login-safely"):
        assert decide(policy, f"{NEW}{path}").permitted, path


def test_every_redirect_hop_is_decided_under_the_same_policy():
    policy = open_web(denied=frozenset({"blocked.example.net"}))
    assert decide_chain(policy, (f"{NEW}/a", "https://other.example.com/b")).permitted
    assert not decide_chain(policy, (f"{NEW}/a", f"{NEW}/sign-in?next=/a")).permitted
    assert not decide_chain(policy, (f"{NEW}/a", "https://blocked.example.net/b")).permitted


# --------------------------------------------------------------------------- retention


def with_policy(harness: Harness, policy: SourcePolicy, **limits: int):
    return replace(harness.brief(**limits), source_policy=policy)


async def test_default_sources_keep_passages_only_and_no_authority(harness):
    long_text = "\n".join(f"Plan {i} costs {i} USD per month." for i in range(400))
    web = FakeWeb(pages={f"{NEW}/pricing": Page(long_text, "text/plain")})
    s = await stage(harness, web, brief=with_policy(harness, open_web()))
    await retain(s, [Candidate(f"{NEW}/pricing", "Pricing", QUERY)])
    pending = await s.corpus.unextracted(s.brief)
    assert 0 < sum(len(p.text) for p in pending) <= 4000
    async with harness.database.transaction() as session:
        document = await session.scalar(select(AcquisitionDocument))
        originals = await session.scalar(select(SourceDocument.id))
    assert document is not None and document.provenance["rule"] == "*"
    assert document.original_document_id is None and originals is None
    assert "authority" not in document.provenance


async def test_paywalls_and_sign_in_walls_are_held_back(harness):
    walled = f"{NEW}/article"
    web = FakeWeb(pages={walled: html("A", "Intro. Subscribe to continue reading.")})
    s = await stage(harness, web, brief=with_policy(harness, open_web()))
    summary = await retain(s, [Candidate(walled, "", QUERY)])
    assert summary.denied == [walled]
    assert await s.corpus.retained_urls(harness.project.id) == set()


async def test_access_controlled_responses_are_not_bypassed(harness):
    locked = f"{NEW}/report"
    web = FakeWeb(pages={locked: Page("Forbidden", status=403)})
    s = await stage(harness, web, brief=with_policy(harness, open_web()))
    summary = await retain(s, [Candidate(locked, "", QUERY)])
    assert summary.failed == [locked] and not summary.outcomes[locked].recoverable


async def test_redirect_into_an_account_area_retains_nothing(harness):
    start = f"{NEW}/pricing"
    web = FakeWeb(
        pages={start: Page("", redirect_to=f"{NEW}/login"), f"{NEW}/login": html("L", "x")}
    )
    s = await stage(harness, web, brief=with_policy(harness, open_web()))
    await retain(s, [Candidate(start, "", QUERY)])
    assert await s.corpus.retained_urls(harness.project.id) == set()


# --------------------------------------------------------------------------- paths and policy changes


async def test_search_known_urls_and_links_use_the_same_decision(harness):
    index = f"https://{PERMITTED}/index"
    page = html("Index", f"<a href='{NEW}/pricing'>Pricing</a> <a href='{NEW}/login'>Log in</a>")
    web = FakeWeb(
        pages={index: page, f"{NEW}/pricing": html("P", "10 USD"), f"{NEW}/x": html("X", "x")},
        results_by_language={"en": [f"{NEW}/x"]},
    )
    policy = open_web(default(), permission(PERMITTED, passages=True))
    brief = replace(with_policy(harness, policy), known_urls=(f"{NEW}/x",))
    s = await stage(harness, web, brief=brief)
    assert [c.url for c in await known_candidates(s)] == [f"{NEW}/x"]
    await retain(s, [Candidate(index, "", QUERY)])
    shown = [o.url for o in await offers(s)]
    assert f"{NEW}/pricing" in shown and f"{NEW}/login" not in shown


async def test_an_old_denial_does_not_outlive_its_policy(harness):
    hit = f"{NEW}/pricing"
    web = FakeWeb(pages={hit: html("P", "10 USD")}, results_by_language={"en": [hit]})
    narrow = await stage(harness, web)  # allowlist only: the new site is refused
    await acquire(narrow, [QUERY])
    assert hit in await narrow.corpus.denials(harness.project.id)
    wide = await stage(harness, web, brief=with_policy(harness, open_web()))
    await acquire(wide, [Query("pricing plans", "en", ("c1",))])
    assert hit in await wide.corpus.retained_urls(harness.project.id)
    async with harness.database.transaction() as session:
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.event == "source_denied"))
        ).all()
    assert [e.details["url"] for e in events] == [hit]  # the history is kept
    assert events[0].details["policy_hash"] == policy_digest(narrow.brief.source_policy)
    # The same refusal under the same policy still suppresses the URL.
    again = await stage(harness, web)
    assert hit in await again.corpus.denials(
        harness.project.id, policy_digest(again.brief.source_policy)
    )


async def test_denials_recorded_before_policy_scoping_do_not_suppress(harness):
    hit = f"https://{DENIED}/terms"
    s = await stage(harness, FakeWeb(pages={hit: html("T", "x")}))
    await s.corpus.record_denial(s.run, hit, "legacy denial")  # no policy recorded
    assert hit in await s.corpus.denials(harness.project.id)  # still reported
    assert await s.corpus.denials(harness.project.id, policy_digest(s.brief.source_policy)) == {}


class RobotsRefused:
    async def fetch(self, url: str) -> FetchedPage:
        return FetchedPage(
            url, url, (url,), 0, "", b"", blocked=f"robots.txt disallows {url}", robots_requests=1
        )


async def test_a_robots_refusal_is_recorded_as_a_denial(harness):
    s = await stage(harness, FakeWeb(pages={}), brief=with_policy(harness, open_web()))
    s = replace(s, fetch=RobotsRefused())
    summary = await retain(s, [Candidate(f"{NEW}/pricing", "", QUERY)])
    assert summary.outcomes[f"{NEW}/pricing"].status == "denied"
    assert "robots.txt" in (await s.corpus.denials(harness.project.id))[f"{NEW}/pricing"]
    assert await s.corpus.retained_urls(harness.project.id) == set()
