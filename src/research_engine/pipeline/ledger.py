"""Global ceilings, the report reserve and dispatch settlement (plan §5.2).

The ledger is in-memory arithmetic over totals the repository restores from
dispatch rows. Every physical call is admitted first and settled once:

- ``admit`` checks ``spent + charged + open + bound <= allowance`` for USD, the
  remaining active time for the bound's seconds, and the relevant count ceiling.
  Admission opens the bound as exposure and counts the call.
- ``settle`` closes it: known cost becomes spend; unknown cost stays charged at
  the bound, so a call is never free because its receipt was lost.

Research admission stops at the report reserve; report admission may use the
whole ceiling. Searches and fetches have no reserve because the report never
searches.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum

from research_engine.config import ModelProfile
from research_engine.pipeline.brief import Limits
from research_engine.pipeline.errors import BudgetLimit, CountLimit, TimeLimit

CENT_FRACTION = Decimal("0.000001")  # the usage table stores six decimal places


class Kind(StrEnum):
    MODEL = "model"
    SEARCH = "search"
    FETCH = "fetch"
    # A child investigation's allocation, admitted as one open exposure (no count).
    CHILD = "child"


class Purpose(StrEnum):
    RESEARCH = "research"
    REPORT = "report"


@dataclass(frozen=True)
class Bound:
    """The most one physical call can cost, in money and in wall time."""

    usd: Decimal
    seconds: float


@dataclass
class Totals:
    """What earlier dispatches of this run already used (restored from rows)."""

    spent: Decimal = Decimal(0)
    charged: Decimal = Decimal(0)
    model_dispatches: int = 0
    searches: int = 0
    fetches: int = 0
    # Programme only: active seconds recorded by its child runs.
    child_seconds: float = 0.0


def usd(value: Decimal | float) -> Decimal:
    """Round up to the precision the usage table keeps; never under-charge."""
    return Decimal(str(value)).quantize(CENT_FRACTION, rounding=ROUND_CEILING)


def model_cost(profile: ModelProfile, input_tokens: int, output_tokens: int) -> Decimal:
    return usd(
        (
            Decimal(input_tokens) * Decimal(str(profile.input_per_million))
            + Decimal(output_tokens) * Decimal(str(profile.output_per_million))
        )
        / 1_000_000
    )


def model_bound(profile: ModelProfile, input_bytes: int) -> Bound:
    """A token is never shorter than one UTF-8 byte, so bytes bound input tokens."""
    return Bound(
        usd=model_cost(profile, input_bytes, profile.max_output_tokens),
        seconds=profile.timeout,
    )


class Ledger:
    def __init__(
        self,
        limits: Limits,
        *,
        totals: Totals | None = None,
        active_seconds: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limits = limits
        self.totals = totals or Totals()
        self.open = Decimal(0)
        self._clock = clock
        self._previous_seconds = active_seconds
        self._segment_start = clock()
        self._paused = False

    @property
    def active_seconds(self) -> float:
        """Time used by this run, counting only while it executes (not while a
        programme waits for its child, whose run records its own time)."""
        if self._paused:
            return self._previous_seconds
        return self._previous_seconds + (self._clock() - self._segment_start)

    def pause(self) -> None:
        self._previous_seconds, self._paused = self.active_seconds, True

    def resume(self) -> None:
        if self._paused:
            self._segment_start, self._paused = self._clock(), False

    def reopen(self, bound: Bound) -> None:
        """A resumed programme whose child is still open: its allocation is exposure
        again (totals restored from rows already include the child's spend so far,
        so this over-counts until ``absorb``, never under-counts)."""
        self.open += bound.usd

    def absorb(self, bound: Bound, totals: Totals) -> None:
        """Close a child allocation: totals are rebuilt from rows (the child's spend,
        counts and time included), so nothing is counted twice."""
        self.open -= bound.usd
        self.totals = totals

    @property
    def exposure(self) -> Decimal:
        return self.totals.charged + self.open

    def admit(self, kind: Kind, bound: Bound, purpose: Purpose = Purpose.RESEARCH) -> None:
        """Raise a ``ResourceLimit`` if the call does not fit; otherwise open it."""
        limits = self.limits
        share = Decimal(1) if purpose is Purpose.REPORT else 1 - limits.report_reserve_fraction
        if self.totals.spent + self.exposure + bound.usd > limits.max_usd * share:
            raise BudgetLimit(f"{kind} call needs ${bound.usd}; {purpose} allowance exhausted")
        used = self.active_seconds + self.totals.child_seconds
        if used + bound.seconds > limits.max_active_seconds * float(share):
            raise TimeLimit(f"{kind} call may take {bound.seconds}s; {purpose} time exhausted")
        self._admit_count(kind, purpose)
        self.open += bound.usd

    def _admit_count(self, kind: Kind, purpose: Purpose) -> None:
        limits, totals = self.limits, self.totals
        if kind is Kind.CHILD:
            return
        if kind is Kind.MODEL:
            ceiling = limits.max_model_dispatches
            if purpose is Purpose.RESEARCH:
                ceiling -= limits.report_dispatches
            if totals.model_dispatches >= ceiling:
                raise CountLimit(f"{purpose} model dispatch ceiling {ceiling} reached")
            totals.model_dispatches += 1
        elif kind is Kind.SEARCH:
            if totals.searches >= limits.max_searches:
                raise CountLimit(f"search ceiling {limits.max_searches} reached")
            totals.searches += 1
        else:
            if totals.fetches >= limits.max_fetches:
                raise CountLimit(f"fetch ceiling {limits.max_fetches} reached")
            totals.fetches += 1

    def settle(self, bound: Bound, cost: Decimal | None) -> Decimal:
        """Close an admitted call. ``None`` means unknown usage: charge the bound.

        Returns what was recorded. A reported cost above the bound is recorded as
        reported; the ledger never pretends a provider charged less.
        """
        self.open -= bound.usd
        if cost is None:
            self.totals.charged += bound.usd
            return bound.usd
        self.totals.spent += cost
        return cost
