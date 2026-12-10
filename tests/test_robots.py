"""robots.txt parsing and matching (RFC 9309)."""

from research_engine.services.robots import TOKEN, RobotsRules, parse

SITE = "https://example.org"


def test_the_engines_group_wins_over_the_wildcard_group():
    rules = parse(
        f"User-agent: *\nDisallow: /\n\nUser-agent: {TOKEN.lower()}\nDisallow: /private/\n"
    )
    assert rules.allows(f"{SITE}/pricing")
    assert not rules.allows(f"{SITE}/private/x")


def test_wildcard_group_applies_and_longest_match_wins():
    rules = parse(
        "# comment\nUser-agent: other\nDisallow: /\n"
        "User-agent: *\nDisallow: /docs/\nAllow: /docs/public/\nDisallow: /*?sort=\n"
        "Disallow: /*.pdf$\n"
    )
    assert not rules.allows(f"{SITE}/docs/a")
    assert rules.allows(f"{SITE}/docs/public/a")
    assert not rules.allows(f"{SITE}/list?sort=price")
    assert not rules.allows(f"{SITE}/files/a.pdf")
    assert rules.allows(f"{SITE}/files/a.pdf.html")
    assert rules.allows(f"{SITE}/robots.txt")


def test_allow_wins_a_tie_and_empty_disallow_allows_all():
    assert parse("User-agent: *\nDisallow: /a\nAllow: /a\n").allows(f"{SITE}/a")
    assert parse("User-agent: *\nDisallow:\n").allows(f"{SITE}/anything")
    assert parse("").allows(f"{SITE}/anything")


def test_groups_naming_the_same_agent_are_merged():
    rules = parse("User-agent: *\nDisallow: /a/\n\nUser-agent: *\nDisallow: /b/\n")
    assert not rules.allows(f"{SITE}/a/x") and not rules.allows(f"{SITE}/b/x")


def test_a_refusing_state_still_allows_robots_txt():
    blocked = RobotsRules(disallow_all=True, note="too large")
    assert not blocked.allows(f"{SITE}/x") and blocked.allows(f"{SITE}/robots.txt")
