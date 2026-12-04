"""Source decisions: URL safety, rules, exclusions and redirect chains. No database."""

from __future__ import annotations

from research_engine.acquisition_config import AcquisitionConfig, SourcePermission
from research_engine.pipeline.brief import SourcePolicy, SourceRule
from research_engine.pipeline.policy import decide, decide_chain, policy_from_config

POLICY = SourcePolicy(
    permitted_hosts=frozenset({"stats.example.gov"}),
    denied_hosts=frozenset({"bank.example.com", "private.stats.example.gov"}),
    rules=(
        SourceRule(
            domain="ministry.example.gov",
            path_prefixes=("/programmes/",),
            excluded_path_prefixes=("/programmes/archive/",),
            excluded_url_substrings=("login",),
        ),
        SourceRule(domain="journal.example.org", full_document=False, max_passage_chars=3000),
    ),
)


def test_unsafe_urls_are_refused_before_any_rule():
    for url in (
        "http://localhost/x",
        "https://user:pw@stats.example.gov/",
        "https://stats.example.gov:8443/",
        "ftp://stats.example.gov/",
        "http://10.0.0.1/",
    ):
        decision = decide(POLICY, url)
        assert not decision.permitted and "unsafe" in decision.reason, url


def test_denied_hosts_win_over_permitted_parents():
    assert decide(POLICY, "https://www.stats.example.gov/a?utm_source=x").permitted
    assert decide(POLICY, "https://www.stats.example.gov/a?utm_source=x").url == (
        "https://www.stats.example.gov/a"
    )
    assert not decide(POLICY, "https://private.stats.example.gov/a").permitted
    assert "denied" in decide(POLICY, "https://bank.example.com/loans").reason


def test_paths_exclusions_and_rule_kinds():
    assert decide(POLICY, "https://ministry.example.gov/programmes/loans").permitted
    assert not decide(POLICY, "https://ministry.example.gov/news").permitted
    assert not decide(POLICY, "https://ministry.example.gov/programmes/archive/1").permitted
    assert not decide(POLICY, "https://ministry.example.gov/programmes/login").permitted
    rule = decide(POLICY, "https://journal.example.org/paper").rule
    assert rule is not None and not rule.full_document
    assert "outside" in decide(POLICY, "https://elsewhere.example.net/").reason


def test_every_redirect_hop_must_pass():
    ok = decide_chain(
        POLICY, ("https://stats.example.gov/old", "https://ministry.example.gov/programmes/new")
    )
    assert ok.permitted and ok.url == "https://ministry.example.gov/programmes/new"
    refused = decide_chain(
        POLICY,
        (
            "https://stats.example.gov/old",
            "https://bank.example.com/terms",
            "https://stats.example.gov/back",
        ),
    )
    assert not refused.permitted and "redirect hop refused" in refused.reason


def test_reviewed_permissions_map_to_rules():
    def permission(domain: str, **values: object) -> SourcePermission:
        return SourcePermission(domain=domain, permission_basis="Reviewed fixture", **values)  # type: ignore[arg-type]

    config = AcquisitionConfig(
        permissions=[
            permission("full.example.gov", full_document=True),
            permission("passages.example.gov", passages=True, max_passage_chars=500),
            permission("pending.example.gov", full_document=True, review_status="pending"),
            permission("noretain.example.gov"),
        ]
    )
    policy = policy_from_config(config, frozenset({"bad.example.com"}))

    assert {r.domain for r in policy.rules} == {"full.example.gov", "passages.example.gov"}
    assert decide(policy, "https://full.example.gov/x").permitted
    assert not decide(policy, "https://pending.example.gov/x").permitted
    passages = decide(policy, "https://passages.example.gov/x").rule
    assert passages is not None and passages.max_passage_chars == 500
