"""Frozen research brief: question, criteria, source policy and limits."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from research_engine.pipeline.errors import ConfigError


@dataclass(frozen=True)
class Criterion:
    criterion_id: str
    text: str


@dataclass(frozen=True)
class SourcePolicy:
    """Minimal frozen policy. Phase 2 maps the reviewed source rules into this.

    A host must be permitted to be retained as evidence. Denied hosts are
    recorded as leads and never fetched for retention.
    """

    permitted_hosts: frozenset[str]
    denied_hosts: frozenset[str] = frozenset()

    def permits(self, host: str) -> bool:
        host = host.lower().removeprefix("www.")
        if any(host == d or host.endswith("." + d) for d in self.denied_hosts):
            return False
        return any(host == p or host.endswith("." + p) for p in self.permitted_hosts)


@dataclass(frozen=True)
class Limits:
    """Approved default: USD, active time and rounds only (plan §3.4, §10)."""

    max_usd: Decimal
    max_active_seconds: float
    max_rounds: int
    report_reserve_fraction: Decimal = Decimal("0.25")
    queries_per_round: int = 6
    documents_per_round: int = 6

    def __post_init__(self) -> None:
        if self.max_usd <= 0 or self.max_active_seconds <= 0:
            raise ConfigError("Run limits must be positive")
        if self.max_rounds < 0:
            raise ConfigError("max_rounds cannot be negative")
        if not Decimal(0) < self.report_reserve_fraction < Decimal(1):
            raise ConfigError("report_reserve_fraction must be between 0 and 1")


@dataclass(frozen=True)
class Brief:
    project_id: uuid.UUID
    question: str
    criteria: tuple[Criterion, ...]
    required_languages: tuple[str, ...]
    jurisdiction: str | None
    source_policy: SourcePolicy
    limits: Limits
    known_urls: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.criteria:
            raise ConfigError("A brief needs at least one criterion")
        ids = [c.criterion_id for c in self.criteria]
        if len(set(ids)) != len(ids):
            raise ConfigError("Criterion IDs must be unique")
