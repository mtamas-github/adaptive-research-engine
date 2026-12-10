"""Source decisions: URL safety, then the frozen policy (plan §6, R04).

A denial is a recorded outcome, never an exception. Every hop of a redirect
chain must pass, so a permitted page cannot launder a denied one.

Open-web default (explicit opt-in only): a reviewed ``*`` permission becomes the
policy's ``default`` rule when the brief sets ``sources.open_web_default``. Order:
unsafe URL, denied host, then any specific rule naming the host (its paths and
exclusions decide; the default never overrides a specific rule), then the default.
The default retains passages only, never whole documents, and always refuses
account, login, checkout and similar paths and holds back pages showing a paywall
or sign-in wall (``BASELINE_*``), whatever the reviewed rule adds. Hosts named by
an unreviewed, pending or no-retention permission are denied rather than left to
the default.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from research_engine.acquisition_config import AcquisitionConfig
from research_engine.pipeline.brief import SourcePolicy, SourceRule
from research_engine.pipeline.errors import ConfigError
from research_engine.services.retrieval import UnsafeURL, canonical_url

UNREVIEWED = "is not a reviewed publisher"
PATH_NOT_GRANTED = "is reviewed, but this path is not among its permitted paths"
DEFAULT_DOMAIN = "*"
DEFAULT_MAX_PASSAGE_CHARS = 8_000
# Path segments the open-web default never fetches: sign-in, account and transaction areas.
BASELINE_SEGMENTS = frozenset(
    {
        "login", "log-in", "logout", "signin", "sign-in", "signup", "sign-up", "register",
        "account", "accounts", "my-account", "myaccount", "profile-edit", "settings",
        "password", "reset-password", "checkout", "cart", "basket", "billing", "admin",
        "wp-admin", "wp-login.php", "inbox", "messages", "dashboard",
    }
)  # fmt: skip
# Page text that marks a paywall or sign-in wall: such pages are held back, not retained.
BASELINE_MARKERS = (
    "subscribe to continue reading",
    "subscribe to keep reading",
    "subscribe to read the full",
    "to continue reading, subscribe",
    "this article is for subscribers",
    "this content is for subscribers",
    "subscribers only",
    "subscriber-only content",
    "members-only content",
    "log in to continue",
    "sign in to continue",
    "sign in to read",
    "log in to read",
    "create a free account to continue",
    "you have reached your article limit",
)


def policy_digest(policy: SourcePolicy) -> str:
    """Identity of a frozen source policy: decisions made under it apply only to it."""
    encoded = json.dumps(policy.identity(), sort_keys=True, default=sorted)
    return hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True)
class SourceDecision:
    url: str  # canonical when the URL is safe, else as given
    rule: SourceRule | None
    reason: str = ""

    @property
    def permitted(self) -> bool:
        return self.rule is not None


def decide(policy: SourcePolicy, url: str) -> SourceDecision:
    try:
        url = canonical_url(url)
    except UnsafeURL as unsafe:
        return SourceDecision(url, None, f"unsafe URL: {unsafe}")
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    if any(_within(host, denied) for denied in policy.denied_hosts):
        return SourceDecision(url, None, f"denied host {host}")
    rules = [*policy.rules, *(SourceRule(domain=h) for h in sorted(policy.permitted_hosts))]
    on_host = [r for r in rules if _within(host, r.domain)]
    if not on_host and policy.default is not None:
        return _by_default(policy.default, url, parts.path)
    if not on_host:
        return SourceDecision(url, None, f"{host} {UNREVIEWED}")
    candidates = [r for r in on_host if _path_granted(r, parts.path)]
    if not candidates:
        return SourceDecision(url, None, f"{host} {PATH_NOT_GRANTED}")
    rule = max(candidates, key=lambda r: (len(r.domain), max(map(len, r.path_prefixes), default=0)))
    if any(parts.path.startswith(p) for p in rule.excluded_path_prefixes) or any(
        token.casefold() in unquote(url).casefold() for token in rule.excluded_url_substrings
    ):
        return SourceDecision(url, None, f"{url} is excluded by the {rule.domain} rule")
    return SourceDecision(url, rule)


def _by_default(rule: SourceRule, url: str, path: str) -> SourceDecision:
    segments = {s.casefold() for s in unquote(path).split("/") if s}
    blocked = sorted(segments & BASELINE_SEGMENTS)
    if blocked:
        return SourceDecision(url, None, f"{url}: the open-web default excludes /{blocked[0]}")
    if any(path.startswith(p) for p in rule.excluded_path_prefixes) or any(
        token.casefold() in unquote(url).casefold() for token in rule.excluded_url_substrings
    ):
        return SourceDecision(url, None, f"{url} is excluded by the open-web default")
    return SourceDecision(url, rule)


def decide_chain(policy: SourcePolicy, chain: tuple[str, ...]) -> SourceDecision:
    """The final hop's decision, or the first hop that fails."""
    decision = SourceDecision("", None, "empty redirect chain")
    for hop in chain:
        decision = decide(policy, hop)
        if not decision.permitted:
            return SourceDecision(decision.url, None, f"redirect hop refused: {decision.reason}")
    return decision


def _within(host: str, domain: str) -> bool:
    """``host`` has ``www.`` removed. A ``www.`` rule names that one site; any other
    rule also covers its subdomains."""
    if domain.startswith("www."):
        return host == domain.removeprefix("www.")
    return host == domain or host.endswith("." + domain)


def _path_granted(rule: SourceRule, path: str) -> bool:
    return not rule.path_prefixes or any(
        path == prefix or (prefix.endswith("/") and path.startswith(prefix))
        for prefix in rule.path_prefixes
    )


def policy_from_config(
    config: AcquisitionConfig, denied_hosts: frozenset[str], open_web_default: bool = False
) -> SourcePolicy:
    """Map reviewed, trusted retention permissions; pending or no-retention rules are left
    out, so those hosts are outside the policy. With ``open_web_default`` the reviewed ``*``
    permission becomes the default rule and those left-out hosts are denied instead."""
    rules = tuple(
        SourceRule(
            domain=p.domain,
            path_prefixes=tuple(p.path_prefixes),
            excluded_path_prefixes=tuple(p.excluded_path_prefixes),
            excluded_url_substrings=tuple(p.excluded_url_substrings),
            full_document=p.full_document,
            max_passage_chars=p.max_passage_chars,
            restriction_markers=tuple(p.restriction_markers),
        )
        for p in config.permissions
        if p.domain != "*"
        and p.review_status == "trusted"
        and p.access
        and p.processing
        and (p.full_document or p.passages)
    )
    if not open_web_default:
        return SourcePolicy(permitted_hosts=frozenset(), denied_hosts=denied_hosts, rules=rules)
    kept = {r.domain for r in rules}
    withheld = frozenset(
        p.domain.lower().removeprefix("www.")
        for p in config.permissions
        if p.domain != DEFAULT_DOMAIN and p.domain not in kept
    )
    return SourcePolicy(
        permitted_hosts=frozenset(),
        denied_hosts=denied_hosts | withheld,
        rules=rules,
        default=_default_rule(config),
    )


def _default_rule(config: AcquisitionConfig) -> SourceRule:
    found = [p for p in config.permissions if p.domain == DEFAULT_DOMAIN]
    if len(found) != 1:
        raise ConfigError("open_web_default needs exactly one reviewed '*' permission")
    p = found[0]
    problems = [
        text
        for failed, text in (
            (p.review_status != "trusted", "it must be reviewed (trusted)"),
            (not (p.access and p.processing and p.passages), "it must allow access and passages"),
            (p.full_document, "it may not retain whole documents"),
            (p.redistribution, "it may not allow redistribution"),
            (p.authority != "unknown", "it may not assign evidential authority"),
            (p.path_prefixes != [], "it may not grant paths"),
            (
                p.max_passage_chars > DEFAULT_MAX_PASSAGE_CHARS,
                f"passages are limited to {DEFAULT_MAX_PASSAGE_CHARS} characters",
            ),
        )
        if failed
    ]
    if problems:
        raise ConfigError("Invalid open-web default permission: " + "; ".join(problems))
    markers = tuple(dict.fromkeys([*BASELINE_MARKERS, *p.restriction_markers]))
    return SourceRule(
        domain=DEFAULT_DOMAIN,
        excluded_path_prefixes=tuple(p.excluded_path_prefixes),
        excluded_url_substrings=tuple(p.excluded_url_substrings),
        full_document=False,
        max_passage_chars=p.max_passage_chars,
        restriction_markers=markers,
    )
