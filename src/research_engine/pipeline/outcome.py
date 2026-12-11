"""The single run outcome record (plan §4.3, §5.5).

The outcome is persisted before the writer runs, so research results survive a
writer failure. Acceptance (operational, substantive, reporting) is judged by a
reviewer, not recorded here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, fields
from decimal import Decimal
from enum import StrEnum
from typing import Any

from research_engine.pipeline.brief import Mode


class StopReason(StrEnum):
    """Why research ended (derived in code: ``pipeline.work.stop_reason``). Only
    answered criteria make a run answered or sufficient; the other reasons name
    what the remaining gaps wait for."""

    ANSWERED = "answered"
    # Every criterion answered to the brief's depth (some required language unsearched).
    SUFFICIENT = "sufficient"
    AWAITING_APPROVAL = "awaiting_approval"  # a person decides on child investigations
    AWAITING_INPUT = "awaiting_input"  # a gap needs information only a person can give
    DEFERRED = "deferred"  # remaining work needs actions this execution cannot take
    BLOCKED = "blocked"  # access to the sources the gaps need is refused
    EXHAUSTED = "exhausted"  # no further approach, or the planning limit
    MAX_ROUNDS = "max_rounds"
    RESOURCE_LIMIT = "resource_limit"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INTEGRITY_FAILURE = "integrity_failure"
    REPORT_ONLY = "report_only"
    # Historical only: runs before research plans stopped with these.
    NO_USEFUL_ACTION = "no_useful_action"
    CHILDREN_PROPOSED = "children_proposed"


class ReportKind(StrEnum):
    NARRATIVE = "narrative"
    PARTIAL_NARRATIVE = "partial_narrative"
    FALLBACK = "fallback"
    NO_EVIDENCE = "no_evidence"
    NONE = "none"


# The answer text of a criterion that has never been assessed against this corpus.
NOT_ASSESSED = "Not assessed"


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
    # The assessor's view of further searching, separate from coverage: "high", "low"
    # or "none" (with its reason). Incomplete + "none" means exhausted, not covered.
    search_value: str = "high"
    search_value_reason: str = ""

    @property
    def exhausted(self) -> bool:
        return self.status is not CriterionStatus.ANSWERED and self.search_value == "none"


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
    # The split of ``dispatches`` (model calls + searches).
    model_dispatches: int | None = None
    # Research coverage derived from the assessments (``investigations.derive_coverage``).
    coverage: str = "not_assessed"
    # Set when a person must act before another execution (e.g. "proposal").
    blocked_reason: str | None = None
    # The executive summary alone, and the technical execution dossier.
    summary_markdown: str = ""
    dossier_markdown: str = ""

    def summary(self) -> str:
        """One block for the CLI: what stopped, why, what was found, what is left, cost."""
        answered = sum(c.status is CriterionStatus.ANSWERED for c in self.criteria.values())
        stale = sum(c.stale for c in self.criteria.values())
        exhausted = sum(c.exhausted for c in self.criteria.values())
        return (
            f"Mode {self.mode.value}; stopped: {self.stop.value} after {self.rounds} round(s)\n"
            f"Criteria answered: {answered}/{len(self.criteria)} ({stale} stale"
            + (f"; {exhausted} incomplete but exhausted" if exhausted else "")
            + ")\n"
            f"Searches {self.searches}, fetches {self.fetches}, documents {self.documents}, "
            f"verified links {self.verified_links}\n"
            f"Left pending: {self.unprocessed_passages} passages, "
            f"{self.unverified_links} links\n"
            f"Report: {self.report.value}; rejected statements {self.rejected_statements}\n"
            f"Spend: ${self.spend_usd} + ${self.charged_exposure_usd} charged for unknown usage, "
            f"over {self.dispatches} dispatches"
            + (
                f" ({self.model_dispatches} model, {self.dispatches - self.model_dispatches}"
                " search)"
                if self.model_dispatches is not None
                else ""
            )
            + (f"\nReview required: {self.review_reason}" if self.review_reason else "")
        )


def to_json(outcome: RunOutcome) -> dict[str, Any]:
    """Lossless JSON for the stored outcome; ``from_json`` returns an equal record."""
    return {
        **{f.name: getattr(outcome, f.name) for f in fields(outcome)},
        "run_id": str(outcome.run_id),
        "mode": outcome.mode.value,
        "stop": outcome.stop.value,
        "report": outcome.report.value,
        "spend_usd": str(outcome.spend_usd),
        "charged_exposure_usd": str(outcome.charged_exposure_usd),
        "searched_languages": sorted(outcome.searched_languages),
        "criteria": {
            key: {
                "status": state.status.value,
                "answer": state.answer,
                "evidence_ids": [str(i) for i in state.evidence_ids],
                "gaps": list(state.gaps),
                "stale": state.stale,
                "search_value": state.search_value,
                "search_value_reason": state.search_value_reason,
            }
            for key, state in outcome.criteria.items()
        },
    }


def from_json(value: dict[str, Any]) -> RunOutcome:
    return RunOutcome(
        **{
            **value,
            "run_id": uuid.UUID(value["run_id"]),
            "mode": Mode(value["mode"]),
            "stop": StopReason(value["stop"]),
            "report": ReportKind(value["report"]),
            "spend_usd": Decimal(value["spend_usd"]),
            "charged_exposure_usd": Decimal(value["charged_exposure_usd"]),
            "searched_languages": frozenset(value["searched_languages"]),
            "criteria": {
                key: CriterionState(
                    criterion_id=key,
                    status=CriterionStatus(state["status"]),
                    answer=state["answer"],
                    evidence_ids=tuple(uuid.UUID(i) for i in state["evidence_ids"]),
                    gaps=tuple(state["gaps"]),
                    stale=state["stale"],
                    search_value=state.get("search_value", "high"),
                    search_value_reason=state.get("search_value_reason", ""),
                )
                for key, state in value["criteria"].items()
            },
        }
    )
