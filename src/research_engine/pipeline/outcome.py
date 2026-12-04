"""The single run outcome record (plan §3.7)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class StopReason(StrEnum):
    ANSWERED = "answered"
    NO_USEFUL_ACTION = "no_useful_action"
    MAX_ROUNDS = "max_rounds"
    RESOURCE_LIMIT = "resource_limit"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INTEGRITY_FAILURE = "integrity_failure"


class ReportKind(StrEnum):
    NARRATIVE = "narrative"
    PARTIAL_NARRATIVE = "partial_narrative"
    FALLBACK = "fallback"
    NO_EVIDENCE = "no_evidence"
    NONE = "none"


class CriterionStatus(StrEnum):
    ANSWERED = "answered"
    PARTIAL = "partial"
    UNANSWERED = "unanswered"


@dataclass(frozen=True)
class CriterionState:
    criterion_id: str
    status: CriterionStatus
    answer: str
    evidence_ids: tuple[uuid.UUID, ...] = ()
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunOutcome:
    run_id: uuid.UUID
    stop: StopReason
    criteria: dict[str, CriterionState]
    report: ReportKind
    report_markdown: str
    rounds: int
    searches: int
    fetches: int
    documents: int
    verified_links: int
    dispatches: int
    rejected_statements: int
    spend_usd: Decimal
    unknown_exposure: Decimal
    searched_languages: frozenset[str] = field(default_factory=frozenset)
    review_reason: str | None = None

    def summary(self) -> str:
        """One block for the CLI: what stopped, why, what was found, cost, report."""
        answered = sum(c.status is CriterionStatus.ANSWERED for c in self.criteria.values())
        return (
            f"Stopped: {self.stop.value} after {self.rounds} round(s)\n"
            f"Criteria answered: {answered}/{len(self.criteria)}\n"
            f"Searches {self.searches}, fetches {self.fetches}, documents {self.documents}, "
            f"verified links {self.verified_links}\n"
            f"Report: {self.report.value}; rejected statements {self.rejected_statements}\n"
            f"Spend: ${self.spend_usd} (+${self.unknown_exposure} unknown) "
            f"over {self.dispatches} dispatches"
            + (f"\nReview required: {self.review_reason}" if self.review_reason else "")
        )
