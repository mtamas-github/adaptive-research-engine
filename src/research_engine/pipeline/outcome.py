"""The single run outcome record (plan §4.3, §5.5).

The outcome is persisted before the writer runs, so research results survive a
writer failure. Acceptance (operational, substantive, reporting) is judged by a
reviewer, not recorded here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from research_engine.pipeline.brief import Mode


class StopReason(StrEnum):
    ANSWERED = "answered"
    NO_USEFUL_ACTION = "no_useful_action"
    MAX_ROUNDS = "max_rounds"
    RESOURCE_LIMIT = "resource_limit"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INTEGRITY_FAILURE = "integrity_failure"
    REPORT_ONLY = "report_only"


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
    # Previous state carried forward because the criterion could not be assessed
    # (packing failure, missing from the response, or synthesis-only on a newer corpus).
    stale: bool = False


@dataclass(frozen=True)
class RunOutcome:
    """Counts (rounds, searches, fetches, documents, verified links, dispatches) are for
    this run. Criteria, pending work and the report cover the project's whole admissible
    corpus, including knowledge from earlier runs."""

    run_id: uuid.UUID
    mode: Mode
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
    # Work still persisted as pending when the run stopped.
    unprocessed_passages: int
    unverified_links: int
    # Settled cost of dispatches with known usage.
    spend_usd: Decimal
    # Conservative charge (admission bound) for dispatches whose usage is unknown.
    charged_exposure_usd: Decimal
    searched_languages: frozenset[str] = field(default_factory=frozenset)
    # Only set for integrity failures; no review is opened otherwise.
    review_reason: str | None = None

    def summary(self) -> str:
        """One block for the CLI: what stopped, why, what was found, what is left, cost."""
        answered = sum(c.status is CriterionStatus.ANSWERED for c in self.criteria.values())
        stale = sum(c.stale for c in self.criteria.values())
        return (
            f"Mode {self.mode.value}; stopped: {self.stop.value} after {self.rounds} round(s)\n"
            f"Criteria answered: {answered}/{len(self.criteria)} ({stale} stale)\n"
            f"Searches {self.searches}, fetches {self.fetches}, documents {self.documents}, "
            f"verified links {self.verified_links}\n"
            f"Left pending: {self.unprocessed_passages} passages, "
            f"{self.unverified_links} links\n"
            f"Report: {self.report.value}; rejected statements {self.rejected_statements}\n"
            f"Spend: ${self.spend_usd} + ${self.charged_exposure_usd} charged for unknown usage, "
            f"over {self.dispatches} dispatches"
            + (f"\nReview required: {self.review_reason}" if self.review_reason else "")
        )
