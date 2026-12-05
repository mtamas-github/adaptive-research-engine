"""Fetch permitted candidates and retain them (plan §4.2 step 2, R04).

Every fetch is admitted and recorded. A redirect chain is checked hop by hop
after the fetch; a refused hop retains nothing and is recorded as a denial.
Restriction markers in the text hold the document back the same way.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal

from pypdf.errors import PyPdfError

from research_engine.pipeline.boundary import FetchedPage
from research_engine.pipeline.discovery import Candidate
from research_engine.pipeline.errors import ProviderError
from research_engine.pipeline.ledger import Bound, Kind
from research_engine.pipeline.policy import decide_chain
from research_engine.pipeline.repository import Dispatch, Receipt, dispatch_key
from research_engine.pipeline.stage import Stage
from research_engine.services.document_text import read_document

MAX_PDF_PAGES = 2_000


@dataclass
class RetainSummary:
    documents: int = 0
    passages: int = 0
    withheld: int = 0
    denied: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


async def retain(stage: Stage, candidates: list[Candidate]) -> RetainSummary:
    summary = RetainSummary()
    for candidate in candidates:
        page = await _fetch(stage, candidate.url)
        if page is None:
            summary.failed.append(candidate.url)
            continue
        await _keep(stage, candidate, page, summary)
    return summary


async def _fetch(stage: Stage, url: str) -> FetchedPage | None:
    bound = Bound(usd=Decimal(0), seconds=stage.fetch_timeout)
    stage.ledger.admit(Kind.FETCH, bound)
    dispatch = Dispatch(
        key=dispatch_key(Kind.FETCH),
        kind=Kind.FETCH,
        agent="fetch",
        provider="web",
        bound=bound,
        identity=url,
    )
    await stage.repo.begin(stage.run, dispatch)
    page: FetchedPage | None = None
    error: str | None = None
    try:
        page = await stage.fetch.fetch(url)
    except ProviderError as failure:
        error = str(failure)
    stage.ledger.settle(bound, Decimal(0))
    await stage.repo.settle(
        stage.run,
        dispatch,
        Receipt(
            status="completed" if page else "failed",
            cost=Decimal(0),
            cost_known=True,
            active_seconds=stage.ledger.active_seconds,
            error=error,
            details={"status": page.status if page else None},
        ),
    )
    return page


async def _keep(
    stage: Stage, candidate: Candidate, page: FetchedPage, summary: RetainSummary
) -> None:
    chain = page.redirect_chain or (page.requested_url, page.final_url)
    decision = decide_chain(stage.brief.source_policy, chain)
    if decision.rule is None:
        await stage.corpus.record_denial(stage.run, decision.url, decision.reason)
        summary.denied.append(decision.url)
        return
    if page.status != 200:
        summary.failed.append(decision.url)
        return
    try:
        read = await asyncio.to_thread(read_document, page.body, page.content_type, MAX_PDF_PAGES)
    except PyPdfError:
        summary.failed.append(decision.url)
        return
    text = read.text
    marker = next(
        (m for m in decision.rule.restriction_markers if m.casefold() in text.casefold()), None
    )
    if marker:
        reason = f"restriction marker {marker!r} found; held back"
        await stage.corpus.record_denial(stage.run, decision.url, reason)
        summary.denied.append(decision.url)
        return
    kept = await stage.corpus.retain(
        stage.run, decision.url, candidate.title, page.body, text, decision.rule, read
    )
    if kept.new:
        summary.documents += 1
        summary.passages += kept.passages
        summary.withheld += kept.withheld
