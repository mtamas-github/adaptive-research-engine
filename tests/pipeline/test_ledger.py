"""Ledger arithmetic: ceilings, the report reserve and settlement. No database."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pipeline_harness import profile

from research_engine.pipeline.brief import Limits
from research_engine.pipeline.errors import BudgetLimit, CountLimit, TimeLimit
from research_engine.pipeline.ledger import Bound, Kind, Ledger, Purpose, Totals, model_bound

TEN_CENTS = Bound(usd=Decimal("0.10"), seconds=1)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def ledger(clock: Clock | None = None, totals: Totals | None = None, **limits: object) -> Ledger:
    values: dict[str, object] = {"max_usd": Decimal("1"), "max_active_seconds": 100, **limits}
    return Ledger(Limits(**values), totals=totals, clock=clock or Clock())  # type: ignore[arg-type]


def test_research_stops_at_the_reserve_and_the_report_may_use_it():
    book = ledger()  # $1 ceiling, 25% reserved: research may use $0.75
    for _ in range(7):
        book.admit(Kind.MODEL, TEN_CENTS)
        book.settle(TEN_CENTS, Decimal("0.10"))
    with pytest.raises(BudgetLimit):
        book.admit(Kind.MODEL, TEN_CENTS)
    for _ in range(3):
        book.admit(Kind.MODEL, TEN_CENTS, Purpose.REPORT)
    with pytest.raises(BudgetLimit):
        book.admit(Kind.MODEL, TEN_CENTS, Purpose.REPORT)


def test_open_and_charged_exposure_count_against_admission():
    book = ledger()
    for _ in range(4):
        book.admit(Kind.MODEL, TEN_CENTS)  # $0.40 open, none settled
    book.settle(TEN_CENTS, None)  # unknown usage: stays charged at the bound
    assert book.exposure == Decimal("0.40") and book.totals.charged == Decimal("0.10")
    book.admit(Kind.MODEL, Bound(Decimal("0.35"), 1))
    with pytest.raises(BudgetLimit):
        book.admit(Kind.MODEL, Bound(Decimal("0.01"), 1))


def test_reported_cost_above_the_bound_is_recorded_as_reported():
    book = ledger()
    book.admit(Kind.MODEL, TEN_CENTS)
    assert book.settle(TEN_CENTS, Decimal("0.30")) == Decimal("0.30")
    assert (book.totals.spent, book.exposure) == (Decimal("0.30"), Decimal(0))


def test_model_dispatch_reserve_and_count_ceilings():
    book = ledger(max_model_dispatches=3, report_dispatches=2, max_searches=1, max_fetches=1)
    free = Bound(Decimal(0), 0)
    book.admit(Kind.MODEL, free)
    with pytest.raises(CountLimit):
        book.admit(Kind.MODEL, free)
    book.admit(Kind.MODEL, free, Purpose.REPORT)
    book.admit(Kind.MODEL, free, Purpose.REPORT)
    with pytest.raises(CountLimit):
        book.admit(Kind.MODEL, free, Purpose.REPORT)
    book.admit(Kind.SEARCH, free)
    book.admit(Kind.FETCH, free)
    with pytest.raises(CountLimit):
        book.admit(Kind.SEARCH, free)
    with pytest.raises(CountLimit):
        book.admit(Kind.FETCH, free)


def test_refused_admission_changes_nothing():
    book = ledger(max_model_dispatches=2, report_dispatches=1)
    with pytest.raises(BudgetLimit):
        book.admit(Kind.MODEL, Bound(Decimal("5"), 1))
    assert book.totals.model_dispatches == 0 and book.open == 0


def test_time_counts_only_while_running_and_reserves_report_time():
    clock = Clock()
    book = Ledger(
        Limits(max_usd=Decimal("1"), max_active_seconds=100),
        active_seconds=60,  # used before a crash; the gap until resume is not counted
        clock=clock,
    )
    clock.now = 10
    assert book.active_seconds == 70
    with pytest.raises(TimeLimit):
        book.admit(Kind.MODEL, Bound(Decimal(0), 10))  # 80 > 75 research seconds
    book.admit(Kind.MODEL, Bound(Decimal(0), 10), Purpose.REPORT)


def test_restored_totals_are_respected():
    book = ledger(totals=Totals(spent=Decimal("0.50"), charged=Decimal("0.20")))
    with pytest.raises(BudgetLimit):
        book.admit(Kind.MODEL, TEN_CENTS)


def test_model_bound_uses_bytes_and_max_output_at_profile_prices():
    bound = model_bound(profile(1.0, max_output_tokens=1_000, timeout=30), input_bytes=9_000)
    assert bound == Bound(usd=Decimal("0.010000"), seconds=30)
