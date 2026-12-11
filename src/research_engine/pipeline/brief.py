"""Frozen research brief: question, criteria, mode, source policy and limits (plan §4.1, §5.2)."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from enum import StrEnum

from research_engine.pipeline.errors import ConfigError


class Action(StrEnum):
    PLAN = "plan"
    SEARCH = "search"
    FETCH = "fetch"
    EXTRACT = "extract"
    VERIFY = "verify"
    ASSESS = "assess"
    WRITE = "write"


class Mode(StrEnum):
    """What a run may do. Frozen in the brief fingerprint, so a resume cannot change it."""

    FULL = "full"
    RETAINED_ONLY = "retained_only"
    SYNTHESIS_ONLY = "synthesis_only"

    def permits(self, action: Action) -> bool:
        return action in _PERMITTED[self]


_PERMITTED: dict[Mode, frozenset[Action]] = {
    Mode.FULL: frozenset(Action),
    Mode.RETAINED_ONLY: frozenset({Action.EXTRACT, Action.VERIFY, Action.ASSESS, Action.WRITE}),
    Mode.SYNTHESIS_ONLY: frozenset({Action.WRITE}),
}


@dataclass(frozen=True)
class Criterion:
    criterion_id: str
    text: str
    # Follow-up investigations: stable keys (``corpus.criterion_key``) of the parent
    # investigation's criteria this one builds on.
    parents: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceRule:
    """One reviewed source permission (plan §6: kept rules, moved behind the policy).

    A trailing slash in a path prefix grants a directory; other entries name exact
    paths. ``full_document=False`` retains passages only, up to ``max_passage_chars``.
    """

    domain: str
    path_prefixes: tuple[str, ...] = ()
    excluded_path_prefixes: tuple[str, ...] = ()
    excluded_url_substrings: tuple[str, ...] = ()
    full_document: bool = True
    max_passage_chars: int = 8_000
    restriction_markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourcePolicy:
    """Frozen source policy. ``pipeline.policy.decide`` applies it to a URL.

    A permitted host is shorthand for a full-document rule on that host. Denied
    hosts win over every rule; they are recorded as leads and never fetched.
    ``default`` is the explicitly enabled open-web rule (domain ``*``), applied only
    to hosts no specific rule names; ``None`` keeps allowlist-only behaviour.
    """

    permitted_hosts: frozenset[str]
    denied_hosts: frozenset[str] = frozenset()
    rules: tuple[SourceRule, ...] = ()
    default: SourceRule | None = None

    def permits(self, host: str) -> bool:
        host = host.lower().removeprefix("www.")
        if any(host == d or host.endswith("." + d) for d in self.denied_hosts):
            return False
        domains = self.permitted_hosts | {rule.domain for rule in self.rules}
        return self.default is not None or any(host == p or host.endswith("." + p) for p in domains)

    def identity(self) -> dict[str, object]:
        """Serialisable identity; a policy without a default keeps its earlier form,
        so existing digests, fingerprints and link states stay valid."""
        value = asdict(self)
        if self.default is None:
            del value["default"]
        return value


@dataclass(frozen=True)
class Limits:
    """Global ceilings only; no per-stage budgets (plan §5.2).

    The report reserve is the only partition: research admission may use
    ``1 - report_reserve_fraction`` of USD and time and all but
    ``report_dispatches`` model dispatches; report admission may use everything.
    Context and document sizes are validated by profiles and retrieval.
    """

    max_usd: Decimal
    max_active_seconds: float
    max_rounds: int = 4
    max_model_dispatches: int = 60
    max_searches: int = 24
    max_fetches: int = 48
    report_reserve_fraction: Decimal = Decimal("0.25")
    report_dispatches: int = 8
    queries_per_round: int = 6
    documents_per_round: int = 6
    max_link_depth: int = 2  # links followed from a search hit or known URL

    def __post_init__(self) -> None:
        if self.max_usd <= 0 or self.max_active_seconds <= 0:
            raise ConfigError("USD and time ceilings must be positive")
        counts = (self.max_rounds, self.max_model_dispatches, self.max_searches, self.max_fetches)
        if min(counts) < 1 or self.queries_per_round < 1 or self.documents_per_round < 1:
            raise ConfigError("Round, dispatch, search, fetch and per-round limits must be ≥ 1")
        if self.max_link_depth < 0:
            raise ConfigError("max_link_depth must be ≥ 0")
        if not Decimal(0) < self.report_reserve_fraction < Decimal(1):
            raise ConfigError("report_reserve_fraction must be between 0 and 1")
        if not 0 < self.report_dispatches < self.max_model_dispatches:
            raise ConfigError("report_dispatches must be positive and below max_model_dispatches")


@dataclass(frozen=True)
class ParentRef:
    """The investigation a follow-up builds on: its run id and the fingerprint of the
    brief it ran with (checked against the run's record before the follow-up runs)."""

    run_id: uuid.UUID
    fingerprint: str


@dataclass(frozen=True)
class ChildCriterion:
    criterion_id: str
    text: str
    # Ids of the programme criteria this criterion's findings inform (knowledge only).
    contributes_to: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChildSpec:
    """A bounded child investigation of a programme. It owns its own question and
    criteria; ``takes_over`` names programme criteria the programme stops researching
    while the child is open. ``max_usd`` authorises its first execution."""

    key: str
    question: str
    criteria: tuple[ChildCriterion, ...]
    takes_over: tuple[str, ...] = ()
    max_usd: Decimal | None = None
    max_rounds: int | None = None


@dataclass(frozen=True)
class Adoption:
    """A finished historical run recorded as an earlier execution of the programme
    (``role="programme"``) or as a child investigation (``role="child"``). Only its
    identity is recorded; the run and its records are never rewritten."""

    run_id: uuid.UUID
    fingerprint: str
    role: str
    question: str
    criteria: tuple[Criterion, ...]
    jurisdiction: str | None
    languages: tuple[str, ...]


@dataclass(frozen=True)
class Programme:
    children: tuple[ChildSpec, ...] = ()
    adopt: tuple[Adoption, ...] = ()
    decomposition: str = "off"  # off | propose
    max_proposals: int = 0

    def __post_init__(self) -> None:
        if self.decomposition not in {"off", "propose"}:
            raise ConfigError("decomposition must be 'off' or 'propose'")
        if self.max_proposals < 0 or (self.max_proposals and self.decomposition == "off"):
            raise ConfigError("max_proposals needs decomposition: propose")
        keys = [c.key for c in self.children]
        if len(set(keys)) != len(keys):
            raise ConfigError("Child keys must be unique")


@dataclass(frozen=True)
class Brief:
    project_id: uuid.UUID
    question: str
    criteria: tuple[Criterion, ...]
    required_languages: tuple[str, ...]
    jurisdiction: str | None
    source_policy: SourcePolicy
    limits: Limits
    mode: Mode = Mode.FULL
    known_urls: tuple[str, ...] = field(default_factory=tuple)
    # Follow-up investigations: the parent run and the brief fingerprint it ran with.
    parent: ParentRef | None = None
    # Research programmes: child investigations, adopted history and decomposition.
    programme: Programme | None = None

    @property
    def parent_keys(self) -> frozenset[str]:
        return frozenset(k for c in self.criteria for k in c.parents)

    def __post_init__(self) -> None:
        if not self.criteria:
            raise ConfigError("A brief needs at least one criterion")
        ids = [c.criterion_id for c in self.criteria]
        if len(set(ids)) != len(ids):
            raise ConfigError("Criterion IDs must be unique")
        if self.programme is not None:
            self._check_programme(self.programme, set(ids))

    def _check_programme(self, programme: Programme, ids: set[str]) -> None:
        if self.parent is not None:
            raise ConfigError("A programme cannot itself be a follow-up (one child level)")
        if programme.children and self.mode is not Mode.FULL:
            raise ConfigError("Programme children run only from a full-mode execution")
        held: dict[str, str] = {}
        for child in programme.children:
            if not child.criteria:
                raise ConfigError(f"Child {child.key} needs at least one criterion")
            named = {p for c in child.criteria for p in c.contributes_to} | set(child.takes_over)
            if named - ids:
                raise ConfigError(f"Child {child.key} names unknown criteria {sorted(named - ids)}")
            for criterion in child.takes_over:
                if criterion in held:
                    raise ConfigError(
                        f"Criterion {criterion} is taken over by {held[criterion]} and {child.key}"
                    )
                held[criterion] = child.key
            if child.max_usd is not None and child.max_usd <= 0:
                raise ConfigError(f"Child {child.key} max_usd must be positive")

    def fingerprint(self) -> str:
        """Stable identity of everything a resume must not change, including the mode."""
        value = asdict(self)
        value["source_policy"] = self.source_policy.identity()
        # Fields added for follow-ups are left out while unused, so briefs written
        # before them keep their fingerprint (and their runs stay resumable).
        if value["parent"] is None:
            del value["parent"]
        if value["programme"] is None:
            del value["programme"]
        for criterion in value["criteria"]:
            if not criterion["parents"]:
                del criterion["parents"]
        payload = json.dumps(value, sort_keys=True, default=_json_default)
        return hashlib.sha256(payload.encode()).hexdigest()


def _json_default(value: object) -> object:
    if isinstance(value, frozenset):
        return sorted(value)
    return str(value)
