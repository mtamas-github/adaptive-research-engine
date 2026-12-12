"""The project corpus on the existing schema: the database is the work queue (plan §3).

- Retained material: ``sources``, ``source_documents`` (original bytes, content
  addressed on disk), ``acquisition_documents`` and ``source_passages``.
- Pending extraction: a permitted passage whose ``provenance.extracted_for`` lacks
  one of the brief's criterion keys.
- Pending verification: ``evidence`` rows still ``unverified``.
- Criteria are ``tasks`` keyed by a hash of their text, so claims (which need a
  task) carry over between runs and briefs of the project.
- Denials are ``audit_events`` (``source_denied``) carrying the policy digest they were
  decided under. They suppress a URL only under that same policy; a new policy decides
  afresh. Every denial record is kept and reported.
- Links found in a retained version are ``document_links`` (see ``pipeline.links``),
  written once with the version; following them is ``link_states``.

Every query filters by project.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from research_engine.db.models import (
    AcquisitionDocument,
    AgentExecution,
    AuditEvent,
    Claim,
    DocumentLink,
    Evidence,
    ResearchTask,
    Source,
    SourceDocument,
    SourcePassage,
)
from research_engine.db.session import Database
from research_engine.pipeline.brief import Brief, Criterion, SourceRule
from research_engine.pipeline.errors import IntegrityViolation
from research_engine.pipeline.links import drafts
from research_engine.pipeline.repository import RunState
from research_engine.services.document_text import TEXT_TRANSFORM, SourceText, normalize_text

PASSAGE_CHARS = 2_400


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def criterion_key(criterion: Criterion) -> str:
    return digest(f"criterion:{criterion.text}")


@dataclass(frozen=True)
class PassageRow:
    passage_id: uuid.UUID
    source_id: uuid.UUID
    document_id: uuid.UUID
    locator: str
    text: str


@dataclass(frozen=True)
class LinkRow:
    evidence_id: uuid.UUID
    claim: str
    stance: str
    passage: str
    passage_id: uuid.UUID | None = None
    locator: str = ""
    claim_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None  # the passage's document version
    start: int = 0  # the passage's offset in that version


@dataclass(frozen=True)
class ClaimDraft:
    text: str
    kind: str
    criterion_ids: tuple[str, ...]
    jurisdictions: tuple[str, ...]
    time_period: str | None
    units: str | None
    references: tuple[tuple[uuid.UUID, str], ...]  # (passage id, stance)
    # Per cited passage: the structural context the claim relies on (ContextItem.record()).
    context: dict[uuid.UUID, tuple[dict[str, Any], ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class ReusableClaim:
    claim_id: uuid.UUID
    passage_id: uuid.UUID
    text: str
    time_period: str | None
    units: str | None


VARIANT_MIN_CHARS = 500  # a page this readable is not mistaken for another URL's boilerplate
ALIASES_KEPT = 50


def _site(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _alias(source: Source, entry: dict[str, Any]) -> None:
    """Record a URL that resolves to ``source`` (once per URL)."""
    aliases = list((source.provenance or {}).get("aliases") or ())
    if entry["url"] == source.canonical_url or any(a["url"] == entry["url"] for a in aliases):
        return
    source.provenance = {**(source.provenance or {}), "aliases": [*aliases, entry][-ALIASES_KEPT:]}


@dataclass(frozen=True)
class Retained:
    document_id: uuid.UUID
    passages: int
    withheld: int
    new: bool


def segments(text: str, size: int = PASSAGE_CHARS) -> list[tuple[int, int, str]]:
    """Cover every character once, preferring line breaks in the second half."""
    result, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind("\n", start + size // 2, end)
            if cut > start:
                end = cut + 1
        result.append((start, end, text[start:end]))
        start = end
    return result


class Corpus:
    def __init__(self, db: Database, storage_dir: Path) -> None:
        self.db, self.storage = db, storage_dir.resolve()

    # ------------------------------------------------------------------ discovery records

    async def attempted_queries(self, project_id: uuid.UUID) -> set[str]:
        """Identities of every search completed in this project, in any run."""
        async with self.db.transaction() as session:
            rows = await session.scalars(
                select(AgentExecution.output["identity"].astext).where(
                    AgentExecution.project_id == project_id,
                    AgentExecution.agent == "search",
                    AgentExecution.status == "completed",
                )
            )
            return {row for row in rows if row}

    async def record_denial(
        self, run: RunState, url: str, reason: str, policy: str | None = None
    ) -> None:
        async with self.db.transaction() as session:
            session.add(
                AuditEvent(
                    project_id=run.project_id,
                    run_id=run.run_id,
                    actor="pipeline",
                    event="source_denied",
                    details={
                        "url": url,
                        "reason": reason,
                        **({"policy_hash": policy} if policy else {}),
                    },
                )
            )

    async def denials(self, project_id: uuid.UUID, policy: str | None = None) -> dict[str, str]:
        """Every recorded denial, or with ``policy`` only those decided under it."""
        async with self.db.transaction() as session:
            rows = await session.scalars(
                select(AuditEvent.details).where(
                    AuditEvent.project_id == project_id, AuditEvent.event == "source_denied"
                )
            )
            return {
                row["url"]: row["reason"]
                for row in rows
                if policy is None or row.get("policy_hash") == policy
            }

    async def record_event(self, run: RunState, event: str, details: dict[str, Any]) -> None:
        async with self.db.transaction() as session:
            session.add(
                AuditEvent(
                    project_id=run.project_id,
                    run_id=run.run_id,
                    actor="pipeline",
                    event=event,
                    details=details,
                )
            )

    async def retained_urls(self, project_id: uuid.UUID) -> set[str]:
        """URLs with at least one readable version, and the URLs known to resolve to
        one (``Source.provenance["aliases"]``: redirect origins and same-content
        variants), so they are not fetched again. A version without text (no
        passages, kept or withheld) stays in the history but does not count, so it
        never prevents a later acquisition."""
        return set(await self.resolve(project_id))

    async def resolve(self, project_id: uuid.UUID) -> dict[str, str]:
        """Every retained URL and alias, to the canonical URL of its source."""
        async with self.db.transaction() as session:
            rows = await session.execute(
                select(Source.canonical_url, Source.provenance["aliases"]).where(
                    Source.project_id == project_id,
                    select(AcquisitionDocument.id)
                    .where(
                        AcquisitionDocument.source_id == Source.id,
                        select(SourcePassage.id)
                        .where(SourcePassage.acquisition_document_id == AcquisitionDocument.id)
                        .exists(),
                    )
                    .exists(),
                )
            )
            result: dict[str, str] = {}
            for url, aliases in rows.all():
                result.update({a["url"]: url for a in aliases or ()})
                result[url] = url
            return result

    # ------------------------------------------------------------------ retention

    async def retain(
        self,
        run: RunState,
        url: str,
        title: str,
        raw: bytes,
        text: str,
        rule: SourceRule,
        read: SourceText | None = None,
        *,
        depth: int = 0,
        discovered: dict[str, Any] | None = None,
        requested: str | None = None,
    ) -> Retained:
        """Store one fetched version, its permitted passages and its links. Idempotent
        per version.

        ``url`` is the canonical final URL, which relative links resolve against.
        ``title`` is the search result's title. The document's own title is preferred
        when it was read without decoding damage. A newer text method (``read.extraction``)
        makes the same bytes a new document version, so earlier versions, their
        passages and their hashes are never touched. ``depth`` and ``discovered`` say
        how the URL was reached (0: search or a known URL; n: n links from one).

        Identical content is not stored, extracted or verified again: a version of
        this source with the same bytes or the same normalised text under the same
        rule; or, for a substantial page, such a version at another URL of the same
        site (a URL variant). ``requested`` is the URL as fetched when it redirected
        to ``url``; it and a variant's URL are recorded as aliases of the source
        they resolve to, with how they were reached, so they are not fetched again.
        A changed text is a new version, as before.
        """
        project_id = run.project_id
        text, normalization = normalize_text(text)
        method = f"|{read.extraction}" if read and read.extraction else ""
        policy_hash = digest(f"{rule!r}|{PASSAGE_CHARS}|{TEXT_TRANSFORM}{method}")
        own_title = read.title if read and read.title and "\ufffd" not in read.title else None
        reached = {
            "run_id": str(run.run_id),
            **({"discovered_via": discovered} if discovered else {}),
        }
        redirected = [{"url": requested, **reached}] if requested and requested != url else []
        async with self.db.transaction() as session:
            same = await self._identical(session, project_id, url, raw, text, policy_hash)
            if same is not None:
                document, at = same
                variant = [{"url": url, **reached}] if at.canonical_url != url else []
                for entry in [*redirected, *variant]:
                    _alias(at, entry)
                return Retained(document.id, 0, 0, new=False)
            source = await self._source(
                session, project_id, url, own_title or title, "document" if own_title else "search"
            )
            for entry in redirected:
                _alias(source, entry)
            original = await self._original(session, source, raw) if rule.full_document else None
            document = AcquisitionDocument(
                project_id=project_id,
                source_id=source.id,
                original_document_id=original.id if original else None,
                raw_content_hash=digest(raw),
                text_hash=digest(text),
                policy_hash=policy_hash,
                byte_size=len(raw),
                provenance={
                    "rule": rule.domain,
                    **run.tags,
                    "text_normalization": normalization,
                    **_reading(read, title, own_title),
                    **({"depth": depth} if depth else {}),
                    **({"discovered_via": discovered} if discovered else {}),
                },
            )
            session.add(document)
            await session.flush()
            spans = self._passages(session, source, document, text, rule)
            await session.flush()
            if read is not None and read.links:
                found, counts = drafts(url, text, read, spans, depth)
                for link in found:
                    session.add(
                        DocumentLink(
                            project_id=project_id,
                            source_id=source.id,
                            acquisition_document_id=document.id,
                            passage_id=link.passage_id,
                            ordinal=link.ordinal,
                            href=link.href,
                            url=link.url,
                            anchor_text=link.anchor_text,
                            heading=link.heading,
                            context=link.context,
                            start_offset=link.start,
                            end_offset=link.end,
                            navigation=link.navigation,
                            depth=link.depth,
                            provenance=dict(run.tags),
                        )
                    )
                document.provenance = {**document.provenance, "links": counts}
            withheld = sum(1 for _ in segments(text)) - len(spans)
            return Retained(document.id, len(spans), withheld, new=True)

    async def _identical(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        url: str,
        raw: bytes,
        text: str,
        policy_hash: str,
    ) -> tuple[AcquisitionDocument, Source] | None:
        """A stored version with this content under the same rule: at ``url`` (same
        bytes or same text), else, for a substantial page, at another URL of the
        same site with the same text and readable passages."""
        query = (
            select(AcquisitionDocument, Source)
            .join(Source, Source.id == AcquisitionDocument.source_id)
            .where(
                AcquisitionDocument.project_id == project_id,
                AcquisitionDocument.policy_hash == policy_hash,
            )
            .order_by(AcquisitionDocument.created_at.desc())
        )
        here = (
            await session.execute(
                query.where(
                    Source.canonical_url == url,
                    (AcquisitionDocument.raw_content_hash == digest(raw))
                    | (AcquisitionDocument.text_hash == digest(text)),
                )
            )
        ).first()
        if here is not None:
            return here[0], here[1]
        if sum(not c.isspace() for c in text) < VARIANT_MIN_CHARS:
            return None
        readable = (
            select(SourcePassage.id)
            .where(
                SourcePassage.acquisition_document_id == AcquisitionDocument.id,
                SourcePassage.text.is_not(None),
            )
            .exists()
        )
        for document, source in (
            await session.execute(
                query.where(
                    AcquisitionDocument.text_hash == digest(text),
                    ~AcquisitionDocument.provenance.has_key("quarantined"),
                    readable,
                )
            )
        ).all():
            if _site(source.canonical_url) == _site(url):
                return document, source
        return None

    async def _source(
        self, session: AsyncSession, project_id: uuid.UUID, url: str, title: str, basis: str
    ) -> Source:
        source = await session.scalar(
            select(Source).where(Source.project_id == project_id, Source.canonical_url == url)
        )
        if source is None:
            source = Source(
                project_id=project_id,
                original_url=url,
                canonical_url=url,
                title=title,
                retrieval_status="retrieved",
                provenance={"title_basis": basis},
            )
            session.add(source)
            await session.flush()
        return source

    async def _original(self, session: AsyncSession, source: Source, raw: bytes) -> SourceDocument:
        content_hash, location = self._store_bytes(source.project_id, raw)
        original = await session.scalar(
            select(SourceDocument).where(
                SourceDocument.source_id == source.id, SourceDocument.content_hash == content_hash
            )
        )
        if original is None:
            original = SourceDocument(
                project_id=source.project_id,
                source_id=source.id,
                content_hash=content_hash,
                location=location,
                byte_size=len(raw),
            )
            session.add(original)
            source.content_hash, source.document_location = content_hash, location
            await session.flush()
        return original

    def _passages(
        self,
        session: AsyncSession,
        source: Source,
        document: AcquisitionDocument,
        text: str,
        rule: SourceRule,
    ) -> list[tuple[int, int, uuid.UUID]]:
        """Add the version's passages; return the spans and ids of those retained."""
        allowance = len(text) if rule.full_document else rule.max_passage_chars
        kept: list[tuple[int, int, uuid.UUID]] = []
        for start, end, chunk in segments(text):
            retain = allowance >= len(chunk)
            allowance -= len(chunk) if retain else 0
            passage_id = uuid.uuid4()
            if retain:
                kept.append((start, end, passage_id))
            session.add(
                SourcePassage(
                    id=passage_id,
                    project_id=source.project_id,
                    source_id=source.id,
                    acquisition_document_id=document.id,
                    content_hash=digest(chunk),
                    text=chunk if retain else None,
                    locator=f"characters {start}:{end}",
                    start_offset=start,
                    end_offset=end,
                    provenance={"retention": "permitted" if retain else "withheld"},
                )
            )
        return kept

    def _store_bytes(self, project_id: uuid.UUID, content: bytes) -> tuple[str, str]:
        """Content-addressed, written once; an existing file must still match its hash."""
        content_hash = digest(content)
        path = self.storage / str(project_id) / "objects" / content_hash[:2] / content_hash
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if digest(path.read_bytes()) != content_hash:
                raise IntegrityViolation(f"Stored document {content_hash} no longer matches")
            return content_hash, str(path)
        descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return content_hash, str(path)

    # ------------------------------------------------------------------ extraction queue

    async def criterion_tasks(self, brief: Brief) -> dict[str, uuid.UUID]:
        """One task per criterion text, created on first use."""
        async with self.db.transaction() as session:
            tasks: dict[str, uuid.UUID] = {}
            for criterion in brief.criteria:
                key = criterion_key(criterion)
                task = await session.scalar(
                    select(ResearchTask).where(
                        ResearchTask.project_id == brief.project_id,
                        ResearchTask.canonical_key == key,
                    )
                )
                if task is None:
                    task = ResearchTask(
                        project_id=brief.project_id,
                        text=criterion.text,
                        canonical_key=key,
                        reason="pipeline criterion",
                    )
                    session.add(task)
                    await session.flush()
                tasks[criterion.criterion_id] = task.id
            return tasks

    async def unextracted(
        self, brief: Brief, exclude: frozenset[uuid.UUID] = frozenset()
    ) -> list[PassageRow]:
        """Permitted passages not yet extracted for every criterion of the brief.

        A follow-up (a brief with parent criteria) only takes passages of eligible
        documents (``eligible_documents``); the others are not skipped, they simply
        wait until the follow-up's own discovery reaches them."""
        keys = {criterion_key(c) for c in brief.criteria}
        eligible = await self.eligible_documents(brief)
        async with self.db.transaction() as session:
            rows = (
                await session.scalars(
                    select(SourcePassage)
                    .join(
                        AcquisitionDocument,
                        AcquisitionDocument.id == SourcePassage.acquisition_document_id,
                    )
                    .where(
                        SourcePassage.project_id == brief.project_id,
                        SourcePassage.text.is_not(None),
                        ~AcquisitionDocument.provenance.has_key("quarantined"),
                    )
                    .order_by(SourcePassage.created_at, SourcePassage.start_offset)
                )
            ).all()
        pending = []
        for row in rows:
            if keys <= set(row.provenance.get("extracted_for", [])):
                continue
            if eligible is not None and row.acquisition_document_id not in eligible:
                continue
            if row.acquisition_document_id in exclude:
                continue
            text = row.text or ""
            if digest(text) != row.content_hash:
                raise IntegrityViolation(f"Passage {row.id} text no longer matches its hash")
            pending.append(
                PassageRow(row.id, row.source_id, row.acquisition_document_id, row.locator, text)
            )
        return pending

    # ------------------------------------------------------------------ follow-ups

    async def eligible_documents(self, brief: Brief) -> set[uuid.UUID] | None:
        """Documents a follow-up extracts from: those that supplied verified evidence
        for a parent criterion, and those its own discovery reached (search results,
        selected links, known URLs or new retrievals: ``document_eligible`` events).
        None when the brief is not a follow-up: every document is eligible."""
        if not brief.parent_keys:
            return None
        keys = {criterion_key(c) for c in brief.criteria}
        async with self.db.transaction() as session:
            evidence = (
                await session.execute(
                    select(
                        SourcePassage.acquisition_document_id, Claim.provenance["criterion_keys"]
                    )
                    .select_from(Evidence)
                    .join(SourcePassage, SourcePassage.id == Evidence.passage_id)
                    .join(Claim, Claim.id == Evidence.claim_id)
                    .where(
                        Evidence.project_id == brief.project_id,
                        Evidence.verification_status == "verified",
                    )
                )
            ).all()
            events = (
                await session.scalars(
                    select(AuditEvent.details).where(
                        AuditEvent.project_id == brief.project_id,
                        AuditEvent.event == "document_eligible",
                    )
                )
            ).all()
        result = {d for d, k in evidence if set(k or ()) & brief.parent_keys}
        result |= {
            uuid.UUID(e["document_id"]) for e in events if set(e.get("criterion_keys", ())) & keys
        }
        return result

    async def make_eligible(
        self, run: RunState, brief: Brief, urls: Iterable[str], via: str
    ) -> int:
        """Follow-ups: the latest readable stored version at each URL becomes eligible
        for the brief's criteria without another retrieval. Search and URL
        deduplication still skip fetching it; this only opens it for extraction."""
        wanted = set(urls)
        eligible = await self.eligible_documents(brief)
        if eligible is None or not wanted:
            return 0
        known = await self.resolve(brief.project_id)
        wanted = {known.get(url, url) for url in wanted}  # an alias opens its source
        async with self.db.transaction() as session:
            rows = (
                await session.execute(
                    select(AcquisitionDocument.id, Source.canonical_url)
                    .join(Source, Source.id == AcquisitionDocument.source_id)
                    .where(
                        Source.project_id == brief.project_id,
                        Source.canonical_url.in_(wanted),
                        ~AcquisitionDocument.provenance.has_key("quarantined"),
                        select(SourcePassage.id)
                        .where(
                            SourcePassage.acquisition_document_id == AcquisitionDocument.id,
                            SourcePassage.text.is_not(None),
                        )
                        .exists(),
                    )
                    .order_by(AcquisitionDocument.created_at)
                )
            ).all()
        latest = {url: document for document, url in rows}  # newest version wins
        keys = sorted(criterion_key(c) for c in brief.criteria)
        added = 0
        for url, document in sorted(latest.items()):
            if document in eligible:
                continue
            await self.record_event(
                run,
                "document_eligible",
                {"document_id": str(document), "url": url, "criterion_keys": keys, "via": via},
            )
            added += 1
        return added

    async def verified_claims(
        self, brief: Brief, passage_ids: list[uuid.UUID]
    ) -> list[ReusableClaim]:
        """Verified claims citing these passages that do not yet serve the brief's
        criteria: candidates for reuse by a follow-up without re-verification."""
        keys = {criterion_key(c) for c in brief.criteria}
        async with self.db.transaction() as session:
            rows = (
                await session.execute(
                    select(Claim, Evidence.passage_id)
                    .join(Evidence, Evidence.claim_id == Claim.id)
                    .where(
                        Claim.project_id == brief.project_id,
                        Evidence.passage_id.in_(passage_ids),
                        Evidence.verification_status == "verified",
                    )
                    .order_by(Claim.created_at, Claim.id)
                )
            ).all()
            roots, served = await _served_roots(session, brief.project_id, keys)
        seen: dict[str, ReusableClaim] = {}
        for claim, passage_id in rows:
            root = roots[str(claim.id)]
            if root in served or root in seen:
                continue  # the same fact already serves these criteria, or is offered
            seen[root] = ReusableClaim(
                claim.id, passage_id, claim.text, claim.time_period, claim.units
            )
        return list(seen.values())

    async def reoffers(self, brief: Brief) -> tuple[list[PassageRow], list[ReusableClaim]]:
        """Reintegration only (a one-criterion view whose ``parents`` are the
        contributing child criteria): verified claims for those criteria on passages
        already extracted for this criterion, not yet copied for it and not yet
        offered for it (``reuse_offered`` on the passage)."""
        if not brief.parent_keys:
            return [], []
        keys = {criterion_key(c) for c in brief.criteria}
        async with self.db.transaction() as session:
            rows = (
                await session.execute(
                    select(Claim, SourcePassage)
                    .join(Evidence, Evidence.claim_id == Claim.id)
                    .join(SourcePassage, SourcePassage.id == Evidence.passage_id)
                    .where(
                        Claim.project_id == brief.project_id,
                        Evidence.verification_status == "verified",
                        SourcePassage.text.is_not(None),
                    )
                    .order_by(Claim.created_at, Claim.id)
                )
            ).all()
            roots, served = await _served_roots(session, brief.project_id, keys)
        passages: dict[uuid.UUID, PassageRow] = {}
        claims: dict[str, ReusableClaim] = {}
        for claim, passage in rows:
            serves = set(claim.provenance.get("criterion_keys", ()))
            root = roots[str(claim.id)]
            if not serves & brief.parent_keys or root in served or root in claims:
                continue  # the same fact already serves this criterion, or is offered
            if not keys <= set(passage.provenance.get("extracted_for", [])):
                continue  # not yet processed: ordinary extraction offers it
            offered = passage.provenance.get("reuse_offered", {})
            if all(str(claim.id) in offered.get(k, []) for k in keys):
                continue
            text = passage.text or ""
            if digest(text) != passage.content_hash:
                raise IntegrityViolation(f"Passage {passage.id} text no longer matches its hash")
            passages[passage.id] = PassageRow(
                passage.id,
                passage.source_id,
                passage.acquisition_document_id,
                passage.locator,
                text,
            )
            claims[root] = ReusableClaim(
                claim.id, passage.id, claim.text, claim.time_period, claim.units
            )
        return list(passages.values()), list(claims.values())

    async def save_reoffer(
        self,
        brief: Brief,
        passages: list[PassageRow],
        picks: list[tuple[uuid.UUID, tuple[str, ...]]],
        offered: list[ReusableClaim],
    ) -> int:
        """Copy the picked claims (``_reuse``) and record every claim offered on these
        passages, picked or not, so the same offer is not made again. The passages'
        ``extracted_for`` is left as it is."""
        tasks = await self.criterion_tasks(brief) if picks else {}
        keys = sorted(criterion_key(c) for c in brief.criteria)
        ids = {p.passage_id for p in passages}
        links = 0
        async with self.db.transaction() as session:
            if picks:
                links += await self._reuse(session, brief, picks, tasks)
            for passage_id in ids:
                row = await session.get(SourcePassage, passage_id, with_for_update=True)
                if row is None:
                    continue
                mine = [str(c.claim_id) for c in offered if c.passage_id == passage_id]
                done = dict(row.provenance.get("reuse_offered", {}))
                for key in keys:
                    done[key] = sorted({*done.get(key, []), *mine})
                row.provenance = {**row.provenance, "reuse_offered": done}
        return links

    async def _reuse(
        self,
        session: AsyncSession,
        brief: Brief,
        picks: list[tuple[uuid.UUID, tuple[str, ...]]],
        tasks: dict[str, uuid.UUID],
    ) -> int:
        """Copy each picked verified claim for the new criteria, with its verified
        evidence links exactly as they are (passage, document version, excerpt,
        stance, verdict, context): no new verification is needed or made."""
        links = 0
        done: set[uuid.UUID] = set()
        for claim_id, criterion_ids in picks:
            original = await session.get(Claim, claim_id)
            if original is None or claim_id in done:
                continue
            done.add(claim_id)
            skip = {"id", "task_id", "provenance", "created_at", "updated_at", "version"}
            values = {
                a.key: getattr(original, a.key)
                for a in Claim.__mapper__.column_attrs
                if a.key not in skip
            }
            claim = Claim(
                **values,
                task_id=tasks[criterion_ids[0]],
                provenance={
                    "criterion_keys": _keys(brief, criterion_ids),
                    "reused_from": str(original.id),
                },
            )
            session.add(claim)
            await session.flush()
            verified = await session.scalars(
                select(Evidence).where(
                    Evidence.claim_id == original.id, Evidence.verification_status == "verified"
                )
            )
            skip = {"id", "claim_id", "provenance", "created_at", "updated_at", "version"}
            for link in verified:
                copied = {
                    a.key: getattr(link, a.key)
                    for a in Evidence.__mapper__.column_attrs
                    if a.key not in skip
                }
                session.add(
                    Evidence(
                        **copied,
                        claim_id=claim.id,
                        provenance={**link.provenance, "reused_from": str(link.id)},
                    )
                )
                links += 1
        return links

    async def save_extraction(
        self,
        brief: Brief,
        passages: list[PassageRow],
        claims: list[ClaimDraft],
        *,
        reused: list[tuple[uuid.UUID, tuple[str, ...]]] | None = None,
    ) -> int:
        """Persist accepted claims and their links, then mark the passages extracted.
        One transaction, so a crash leaves the passages pending and nothing half-saved."""
        tasks = await self.criterion_tasks(brief)
        keys = sorted(criterion_key(c) for c in brief.criteria)
        by_id = {p.passage_id: p for p in passages}
        links = 0
        async with self.db.transaction() as session:
            if reused:
                links += await self._reuse(session, brief, reused, tasks)
            for draft in claims:
                claim = Claim(
                    project_id=brief.project_id,
                    task_id=tasks[draft.criterion_ids[0]],
                    text=draft.text,
                    kind=draft.kind,
                    jurisdiction=", ".join(draft.jurisdictions) or None,
                    time_period=draft.time_period,
                    units=draft.units,
                    provenance={"criterion_keys": _keys(brief, draft.criterion_ids)},
                )
                session.add(claim)
                await session.flush()
                for passage_id, stance in draft.references:
                    passage = by_id[passage_id]
                    session.add(
                        Evidence(
                            project_id=brief.project_id,
                            source_id=passage.source_id,
                            passage_id=passage.passage_id,
                            claim_id=claim.id,
                            locator=passage.locator,
                            excerpt=passage.text,
                            stance=stance,
                            provenance={
                                "acquisition_document_id": str(passage.document_id),
                                **(
                                    {"context": list(draft.context[passage_id])}
                                    if draft.context.get(passage_id)
                                    else {}
                                ),
                            },
                        )
                    )
                    links += 1
            await self._mark_extracted(session, brief.project_id, list(by_id), keys)
        return links

    async def _mark_extracted(
        self, session: AsyncSession, project_id: uuid.UUID, ids: list[uuid.UUID], keys: list[str]
    ) -> None:
        rows = await session.scalars(
            select(SourcePassage).where(
                SourcePassage.project_id == project_id, SourcePassage.id.in_(ids)
            )
        )
        for row in rows:
            done = sorted(set(row.provenance.get("extracted_for", [])) | set(keys))
            row.provenance = {**row.provenance, "extracted_for": done}

    async def skip_extraction(self, brief: Brief, passage: PassageRow, reason: str) -> None:
        """A passage that cannot be sent is marked so it does not stay pending forever."""
        async with self.db.transaction() as session:
            keys = sorted(criterion_key(c) for c in brief.criteria)
            await self._mark_extracted(session, brief.project_id, [passage.passage_id], keys)
            row = await session.get(SourcePassage, passage.passage_id)
            if row is not None:
                row.provenance = {**row.provenance, "extraction_skipped": reason}

    # ------------------------------------------------------------------ verification queue

    async def pending_links(
        self, project_id: uuid.UUID, keys: frozenset[str] | None = None
    ) -> list[LinkRow]:
        """Unverified evidence links; with ``keys``, only those of claims serving one of
        these criteria (a verification set is one claim, so sets stay whole)."""
        async with self.db.transaction() as session:
            rows = (
                await session.execute(
                    select(
                        Evidence.id,
                        Claim.text,
                        Evidence.stance,
                        Evidence.excerpt,
                        Evidence.passage_id,
                        Evidence.locator,
                        Evidence.claim_id,
                        SourcePassage.acquisition_document_id,
                        SourcePassage.start_offset,
                        Claim.provenance,
                    )
                    .join(Claim, Claim.id == Evidence.claim_id)
                    .outerjoin(SourcePassage, SourcePassage.id == Evidence.passage_id)
                    .where(
                        Evidence.project_id == project_id,
                        Evidence.verification_status == "unverified",
                    )
                    .order_by(Evidence.created_at, Evidence.id)
                )
            ).all()
        return [
            LinkRow(
                evidence_id=r[0],
                claim=r[1],
                stance=r[2],
                passage=r[3],
                passage_id=r[4],
                locator=r[5],
                claim_id=r[6],
                document_id=r[7],
                start=r[8] or 0,
            )
            for r in rows
            if keys is None or set((r[9] or {}).get("criterion_keys") or ()) & keys
        ]

    async def save_verdicts(
        self,
        project_id: uuid.UUID,
        verdicts: dict[uuid.UUID, tuple[bool, dict[str, Any]]],
        *,
        run: RunState,
        status_if_rejected: str = "rejected",
    ) -> None:
        async with self.db.transaction() as session:
            rows = await session.scalars(
                select(Evidence).where(
                    Evidence.project_id == project_id, Evidence.id.in_(list(verdicts))
                )
            )
            for row in rows:
                verified, detail = verdicts[row.id]
                row.verification_status = "verified" if verified else status_if_rejected
                row.provenance = {**row.provenance, "verdict": detail, **run.tags}


def _reading(read: SourceText | None, search_title: str, own_title: str | None) -> dict[str, Any]:
    """What reading the document established, kept on its version."""
    if read is None:
        return {}
    value: dict[str, Any] = {
        "document_metadata": {
            "title": own_title,
            "title_as_read": read.title,
            "search_title": search_title,
            "publisher": read.publisher,
        }
    }
    if read.extraction:
        value["text_method"] = read.extraction
    if read.decoding is not None:
        value["decoding"] = read.decoding
    if read.structure is not None:
        value["structure"] = read.structure
    return value


def _keys(brief: Brief, criterion_ids: tuple[str, ...]) -> list[str]:
    by_id = {c.criterion_id: c for c in brief.criteria}
    return [criterion_key(by_id[i]) for i in criterion_ids]


async def _served_roots(
    session: AsyncSession, project_id: uuid.UUID, keys: set[str]
) -> tuple[dict[str, str], set[str]]:
    """Each claim's original (following ``reused_from`` copies back to the claim first
    written from a passage), and the originals already serving any of ``keys``. A
    reused copy is the same fact as its original, so it is never offered back to a
    criterion its original (or another copy of it) already serves."""
    rows = (
        await session.execute(
            select(Claim.id, Claim.provenance).where(Claim.project_id == project_id)
        )
    ).all()
    parent = {str(i): p.get("reused_from") for i, p in rows}

    def root(claim_id: str) -> str:
        seen: set[str] = set()
        while (up := parent.get(claim_id)) and claim_id not in seen:
            seen.add(claim_id)
            claim_id = up
        return claim_id

    roots = {str(i): root(str(i)) for i, _ in rows}
    served = {roots[str(i)] for i, p in rows if set(p.get("criterion_keys", ())) & keys}
    return roots, served
