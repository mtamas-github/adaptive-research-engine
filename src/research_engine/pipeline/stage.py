"""What every stage receives. The loop builds one per run (phase 3)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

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
