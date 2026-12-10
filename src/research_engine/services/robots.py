"""robots.txt rules (RFC 9309), parsed and matched without fetching anything.

The group for the engine's product token applies, or else the ``*`` group; several
groups naming the same agent are merged. The longest matching rule wins and ``Allow``
wins a tie; ``*`` matches any characters and a trailing ``$`` anchors the end. No
matching rule means allowed, and ``/robots.txt`` itself is always allowed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

TOKEN = "AdaptiveResearchEngine"
USER_AGENT = f"{TOKEN}/1.0 (research retrieval; respects robots.txt)"
MAX_ROBOTS_BYTES = 512_000  # RFC 9309 asks crawlers to parse at least 500 KiB


@dataclass(frozen=True)
class RobotsRules:
    rules: tuple[tuple[bool, str], ...] = ()  # (allow, path pattern)
    disallow_all: bool = False
    note: str = ""  # why every path is refused, when it is

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if parts.path == "/robots.txt":
            return True
        if self.disallow_all:
            return False
        best: tuple[int, bool] | None = None
        for allow, pattern in self.rules:
            if _matches(pattern, path):
                candidate = (len(pattern), allow)
                if best is None or candidate > best:
                    best = candidate
        return best is None or best[1]


def parse(text: str, token: str = TOKEN) -> RobotsRules:
    groups: list[tuple[set[str], list[tuple[bool, str]]]] = []
    agents: set[str] = set()
    rules: list[tuple[bool, str]] = []
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                groups.append((agents, rules))
                agents, rules, in_rules = set(), [], False
            agents.add(value.lower())
        elif key in {"allow", "disallow"} and agents:
            in_rules = True
            if value:
                rules.append((key == "allow", value))
    if agents:
        groups.append((agents, rules))
    own = [r for a, rs in groups if token.lower() in a for r in rs]
    if any(token.lower() in a for a, _ in groups):
        return RobotsRules(tuple(own))
    return RobotsRules(tuple(r for a, rs in groups if "*" in a for r in rs))


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    body = re.escape(pattern.rstrip("$")).replace(r"\*", ".*")
    return re.match(body + ("$" if anchored else ""), path) is not None
