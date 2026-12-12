"""Fetch permitted candidates and retain them (plan §4.2 step 2, R04).

Every fetch is admitted and recorded. A redirect chain is checked hop by hop
after the fetch; a refused hop retains nothing and is recorded as a denial.
Restriction markers in the text hold the document back the same way.

Each candidate's outcome is reported by URL: ``retained``, ``unchanged`` (this
version was already held), ``denied``, or ``failed`` with whether a later attempt
could succeed (transport errors, timeouts, 408/425/429 and 5xx are recoverable).
A permitted page that yields no readable text at all, or that is only an access
challenge (a short page carrying a specific bot-check phrase), fails without being
retained and is recorded as ``source_unreadable``; other short readable text is
retained. Challenges are never answered or bypassed.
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
from research_engine.pipeline.policy import decide_chain, policy_digest
from research_engine.pipeline.repository import Dispatch, Receipt, dispatch_key
from research_engine.pipeline.stage import Stage
from research_engine.services.document_text import read_document

MAX_PDF_PAGES = 2_000


RECOVERABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class Outcome:
    status: str  # retained | unchanged | denied | failed
    reason: str = ""
    recoverable: bool = False
    document: str = ""  # retained: the new document version's id


@dataclass
class RetainSummary:
    documents: int = 0
    passages: int = 0
    withheld: int = 0
    denied: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    outcomes: dict[str, Outcome] = field(default_factory=dict)  # by candidate URL


# Phrases that only bot-check / access-challenge interstitials use. Generic words on
# their own ("captcha", "just a moment") are deliberately absent: legitimate pages use
# them too.
CHALLENGE_PHRASES = (
    "checking your browser before accessing",
    "checking if the site connection is secure",
    "please stand by, while we are checking your browser",
    "verify you are human by completing the action below",
    "verifying you are human",
    "please verify you are a human",
    "press & hold to confirm you are a human",
    "press and hold to confirm you are a human",
    "enable javascript and cookies to continue",
    "please complete the security check to access",
    "attention required! | cloudflare",
    "ddos protection by cloudflare",
    "access to this page has been denied because we believe you are using automation",
    "your request has been blocked by our bot protection",
)
CHALLENGE_MAX_CHARS = 1500  # readable (non-whitespace) characters


def challenge_phrase(text: str) -> str | None:
    """The challenge phrase a short page carries, if it is an access challenge."""
    if sum(not c.isspace() for c in text) > CHALLENGE_MAX_CHARS:
        return None
    folded = " ".join(text.casefold().split())
    return next((p for p in CHALLENGE_PHRASES if p in folded), None)


async def retain(stage: Stage, candidates: list[Candidate]) -> RetainSummary:
    summary = RetainSummary()
    for candidate in candidates:
        page, failure = await _fetch(stage, candidate.url)
        if page is None:
            summary.failed.append(candidate.url)
            recoverable = failure is None or failure.retryable
            summary.outcomes[candidate.url] = Outcome("failed", str(failure or ""), recoverable)
            continue
        summary.outcomes[candidate.url] = await _keep(stage, candidate, page, summary)
    return summary


async def _fetch(stage: Stage, url: str) -> tuple[FetchedPage | None, ProviderError | None]:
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
    failure: ProviderError | None = None
    try:
        page = await stage.fetch.fetch(url)
    except ProviderError as caught:
        failure, error = caught, str(caught)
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
            details={
                "status": page.status if page else None,
                **(
                    {"robots_requests": page.robots_requests}
                    if page and page.robots_requests
                    else {}
                ),
                **({"blocked": page.blocked} if page and page.blocked else {}),
            },
        ),
    )
    return page, failure


async def _keep(
    stage: Stage, candidate: Candidate, page: FetchedPage, summary: RetainSummary
) -> Outcome:
    if page.blocked:
        await stage.corpus.record_denial(
            stage.run, page.final_url, page.blocked, policy_digest(stage.brief.source_policy)
        )
        summary.denied.append(page.final_url)
        return Outcome("denied", page.blocked)
    chain = page.redirect_chain or (page.requested_url, page.final_url)
    decision = decide_chain(stage.brief.source_policy, chain)
    if decision.rule is None:
        await stage.corpus.record_denial(
            stage.run, decision.url, decision.reason, policy_digest(stage.brief.source_policy)
        )
        summary.denied.append(decision.url)
        return Outcome("denied", decision.reason)
    if page.status != 200:
        summary.failed.append(decision.url)
        return Outcome("failed", f"HTTP {page.status}", page.status in RECOVERABLE_STATUS)
    try:
        read = await asyncio.to_thread(read_document, page.body, page.content_type, MAX_PDF_PAGES)
    except PyPdfError:
        summary.failed.append(decision.url)
        return Outcome("failed", "unreadable PDF")
    text = read.text
    challenge = challenge_phrase(text)
    if challenge or not any(not c.isspace() for c in text):
        reason = (
            f"access challenge page ({challenge!r})"
            if challenge
            else f"no readable text ({len(page.body)} bytes, {page.content_type or 'unknown type'})"
        )
        await stage.corpus.record_event(
            stage.run,
            "source_unreadable",
            {
                "url": decision.url,
                "reason": reason,
                "policy_hash": policy_digest(stage.brief.source_policy),
            },
        )
        summary.failed.append(decision.url)
        return Outcome("failed", reason)
    marker = next(
        (m for m in decision.rule.restriction_markers if m.casefold() in text.casefold()), None
    )
    if marker:
        reason = f"restriction marker {marker!r} found; held back"
        await stage.corpus.record_denial(
            stage.run, decision.url, reason, policy_digest(stage.brief.source_policy)
        )
        summary.denied.append(decision.url)
        return Outcome("denied", reason)
    kept = await stage.corpus.retain(
        stage.run,
        decision.url,
        candidate.title,
        page.body,
        text,
        decision.rule,
        read,
        depth=candidate.depth,
        discovered=dict(candidate.via) if candidate.via else None,
        requested=candidate.url,
    )
    if stage.brief.parent_keys:  # a follow-up extracts what it retrieves itself
        await stage.corpus.make_eligible(stage.run, stage.brief, [decision.url], "retrieved")
    if not kept.new:
        return Outcome("unchanged")
    summary.documents += 1
    summary.passages += kept.passages
    summary.withheld += kept.withheld
    return Outcome("retained", document=str(kept.document_id))
