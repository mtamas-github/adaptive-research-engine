"""Source decisions: URL safety, then the frozen policy (plan §6, R04).

A denial is a recorded outcome, never an exception. Every hop of a redirect
chain must pass, so a permitted page cannot launder a denied one.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from urllib.parse import unquote, urlsplit

from research_engine.acquisition_config import AcquisitionConfig
from research_engine.pipeline.brief import SourcePolicy, SourceRule
from research_engine.services.retrieval import UnsafeURL, canonical_url

UNREVIEWED = "is not a reviewed publisher"
PATH_NOT_GRANTED = "is reviewed, but this path is not among its permitted paths"


def policy_digest(policy: SourcePolicy) -> str:
    """Identity of a frozen source policy: decisions made under it apply only to it."""
    encoded = json.dumps(asdict(policy), sort_keys=True, default=sorted)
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


def policy_from_config(config: AcquisitionConfig, denied_hosts: frozenset[str]) -> SourcePolicy:
    """Map reviewed, trusted retention permissions; pending or no-retention rules are left
    out, so those hosts are outside the policy."""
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
    return SourcePolicy(permitted_hosts=frozenset(), denied_hosts=denied_hosts, rules=rules)
