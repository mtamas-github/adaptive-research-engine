"""Link discovery records, made when a document version is retained (pure functions).

- A link is recorded only when its anchor lies entirely inside text the source
  permission retained. Its anchor text, heading and context are cut from that
  retained text only (context never crosses into a withheld passage), so link
  metadata never carries more of a source than its permission allows. Links in
  withheld regions are not recorded at all; their number is noted on the version.
- Relative links resolve against ``<base href>`` when it is safe, else against the
  final URL of the redirect chain. The result goes through the same
  ``canonical_url`` as search hits, so deduplication is consistent.
- Self-links, fragment-only links, non-HTTP schemes, unsafe URLs and a listing's
  own parent directories are dropped. Navigation links are kept and marked: being
  in navigation is a ranking signal (``pipeline.follow``), never a reason to drop.
- Records are immutable. Following a link is execution state (``LinkState``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

from research_engine.services.document_text import SourceText
from research_engine.services.retrieval import UnsafeURL, canonical_url

MAX_LINKS_PER_DOCUMENT = 500
CONTEXT_CHARS = 200  # each side of the anchor, within retained text
TEXT_CHARS = 300  # anchor text and heading
HEADING_KINDS = frozenset({"heading", "table_caption"})
# Formats the engine cannot read: recorded as access leads, never fetched.
UNREADABLE = frozenset(
    {
        ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".tar",
        ".xlsx", ".xlsm", ".xls", ".ods", ".docx", ".doc", ".odt", ".pptx", ".ppt",
        ".nc", ".grib", ".grb", ".hdf", ".h5", ".tif", ".tiff", ".shp", ".parquet",
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".mp3", ".mp4", ".avi",
        ".exe", ".dmg", ".iso", ".msi", ".apk",
    }
)  # fmt: skip


@dataclass(frozen=True)
class LinkDraft:
    passage_id: uuid.UUID
    ordinal: int
    href: str
    url: str
    anchor_text: str
    heading: str | None
    context: str
    start: int
    end: int
    navigation: bool
    depth: int


@dataclass(frozen=True)
class Region:
    """Contiguous retained text: consecutive permitted passages."""

    start: int
    end: int
    passages: tuple[tuple[int, int, uuid.UUID], ...]

    def holds(self, start: int, end: int) -> bool:
        return self.start <= start and end <= self.end

    def passage_at(self, offset: int) -> uuid.UUID:
        return next(p for s, e, p in self.passages if s <= offset < e or offset == e == self.end)


def resolve(document_url: str, base_href: str | None, href: str) -> str | None:
    """The canonical absolute URL of ``href``, or None when it cannot be followed."""
    href = href.strip()
    if not href or href.startswith("#"):
        return None
    scheme = urlsplit(href).scheme.lower()
    if scheme and scheme not in {"http", "https"}:
        return None
    base = document_url
    if base_href:
        try:
            base = canonical_url(urljoin(document_url, base_href))
        except (UnsafeURL, ValueError):
            pass  # an unusable <base> is ignored
    try:
        return canonical_url(urljoin(base, href))
    except (UnsafeURL, ValueError):
        return None


def unreadable(url: str) -> bool:
    return PurePosixPath(urlsplit(url).path).suffix.lower() in UNREADABLE


def ancestor(document_url: str, url: str) -> bool:
    """A parent directory of the document (a listing's "Parent Directory" link)."""
    doc, link = urlsplit(document_url), urlsplit(url)
    if doc.hostname != link.hostname or link.query:
        return False
    path = link.path if link.path.endswith("/") else link.path + "/"
    return doc.path != link.path and doc.path.startswith(path)


def regions(kept: list[tuple[int, int, uuid.UUID]]) -> list[Region]:
    merged: list[Region] = []
    for start, end, passage_id in sorted(kept):
        if merged and merged[-1].end == start:
            last = merged[-1]
            merged[-1] = Region(last.start, end, (*last.passages, (start, end, passage_id)))
        else:
            merged.append(Region(start, end, ((start, end, passage_id),)))
    return merged


def drafts(
    document_url: str,
    text: str,
    read: SourceText,
    kept: list[tuple[int, int, uuid.UUID]],
    depth: int,
) -> tuple[list[LinkDraft], dict[str, int]]:
    """Links that may be recorded for this version, and counts of the rest."""
    areas = regions(kept)
    headings = _headings(read.structure)
    counts = {"found": len(read.links), "outside_retained_text": 0, "not_followable": 0}
    result: list[LinkDraft] = []
    for anchor in read.links:
        if len(result) >= MAX_LINKS_PER_DOCUMENT:
            counts["over_limit"] = counts.get("over_limit", 0) + 1
            continue
        url = resolve(document_url, read.base_href, anchor.href)
        if url is None or url == document_url or ancestor(document_url, url):
            counts["not_followable"] += 1
            continue
        area = next((r for r in areas if r.holds(anchor.start, anchor.end)), None)
        if area is None:
            counts["outside_retained_text"] += 1
            continue
        heading = next(
            (
                text[s:e].strip()[:TEXT_CHARS]
                for s, e in reversed(headings)
                if e <= anchor.start and any(r.holds(s, e) for r in areas)
            ),
            None,
        )
        context = text[
            max(area.start, anchor.start - CONTEXT_CHARS) : min(
                area.end, anchor.end + CONTEXT_CHARS
            )
        ]
        result.append(
            LinkDraft(
                passage_id=area.passage_at(anchor.start),
                ordinal=len(result),
                href=anchor.href[:2000],
                url=url,
                anchor_text=" ".join(text[anchor.start : anchor.end].split())[:TEXT_CHARS],
                heading=heading or None,
                context=" ".join(context.split()),
                start=anchor.start,
                end=anchor.end,
                navigation=anchor.navigation,
                depth=depth + 1,
            )
        )
    return result, counts


def _headings(structure: dict[str, Any] | None) -> list[tuple[int, int]]:
    spans = (structure or {}).get("spans", [])
    return sorted((s["start"], s["end"]) for s in spans if s.get("kind") in HEADING_KINDS)
