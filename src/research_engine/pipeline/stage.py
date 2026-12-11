"""What every stage receives. The loop builds one per run (phase 3)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from research_engine.pipeline.boundary import FetchPort, SearchPort
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import Caller
from research_engine.pipeline.corpus import Corpus
from research_engine.pipeline.ledger import Ledger
from research_engine.pipeline.repository import Repository, RunState


@dataclass(frozen=True)
class Stage:
    brief: Brief
    run: RunState
    repo: Repository
    corpus: Corpus
    ledger: Ledger
    caller: Caller
    search: SearchPort
    fetch: FetchPort
    search_usd_per_credit: Decimal = Decimal("0.008")
    search_retries: int = 2
    fetch_timeout: float = 30.0
    # Programme executions and their children: verification, selected links and
    # search allocation are limited to this brief's criteria instead of the project.
    isolated: bool = False
    # Programme only: documents retrieved by its child runs, which reach the
    # programme through reintegration instead of its ordinary extraction.
    excluded_documents: frozenset[uuid.UUID] = frozenset()
    # Programme only: its child investigations with their state, shown to the
    # assessor as context; "ref" labels them in the request, "task" is the task id.
    investigations: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    # Programme only: what this execution can do now (mode, available actions,
    # proposals left), shown to the assessor (``programme.execution_context``).
    execution: Mapping[str, Any] = field(default_factory=dict)
    # Programme only, propose mode: proposals refused earlier, with their reasons.
    rejected_proposals: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    # Programme only: runs a child brief as its own pipeline run (``loop.run``).
    runner: Callable[[Brief, uuid.UUID], Awaitable[Any]] | None = None

    @property
    def scope_keys(self) -> frozenset[str] | None:
        """Criterion keys the work queues are limited to; None means project-wide."""
        if not self.isolated:
            return None
        from research_engine.pipeline.corpus import criterion_key

        return frozenset(criterion_key(c) for c in self.brief.criteria)
