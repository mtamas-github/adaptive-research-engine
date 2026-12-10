"""Decode fetched documents by their declared encoding and read HTML structure.

Decoding (``decode``):

- A byte-order mark wins. Otherwise the HTTP ``Content-Type`` charset and the
  document's ``<meta>`` declaration are the candidates, in that order.
- A label that names no known encoding is recorded as a problem and ignored.
- When the two declarations conflict, bytes that are valid UTF-8 are read as
  UTF-8 when either declaration says so (legacy single-byte text is almost never
  valid multi-byte UTF-8 by chance). Otherwise the first declaration that decodes
  the bytes without error is used. The conflict and its resolution are recorded.
- A legacy declaration on bytes that are valid multi-byte UTF-8 is treated as
  wrong: the text is read as UTF-8 and the mismatch recorded.
- With no usable declaration the bytes must be valid UTF-8.
- Bytes that cannot be decoded under the chosen encoding are replaced with U+FFFD,
  counted, and the decoding is recorded as degraded. Nothing is dropped silently.

Structure (``parse_html``): the visible text is rebuilt block by block, with table
rows on their own lines and cells separated by `` | ``. Alongside it, the character
spans of headings, table captions, column-heading rows and in-table section rows
are recorded, so the context of any later position can be quoted exactly from the
same document version. Headings inside navigation, asides, headers and footers are
not structure. Nested tables are flattened into their cell.

Links: every ``<a href>`` is recorded with the span of its anchor text in the
rebuilt text and whether it sits in navigation, an aside, a header or a footer
(a ranking signal, never a reason to drop it). ``<base href>`` is kept for
resolving relative links. Whether a link may be retained is decided later, against
the passages the source permission keeps (``pipeline.links``).
"""

from __future__ import annotations

import codecs
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from bs4 import BeautifulSoup, Tag
from bs4.element import (
    CData,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
)

# v2: label rows below headings are sections; v3: a top label row followed directly by
# data (no column headings in that table) is a section, not a title.
STRUCTURE_METHOD = "html-structure-v4"  # v4: links recorded

# Labels whose WHATWG meaning differs from Python's codec of the same name.
_ALIASES = {
    "iso-8859-1": "cp1252",
    "iso8859-1": "cp1252",
    "latin1": "cp1252",
    "latin-1": "cp1252",
    "l1": "cp1252",
    "ascii": "cp1252",
    "us-ascii": "cp1252",
    "windows-1252": "cp1252",
    "x-cp1250": "cp1250",
    "windows-1250": "cp1250",
    "iso-8859-2": "iso8859-2",
    "latin2": "iso8859-2",
    "l2": "iso8859-2",
    "utf8": "utf-8",
    "unicode-1-1-utf-8": "utf-8",
}
_BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
_HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([^"';\s]+)""", re.I)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([^"'>;\s/]+)""", re.I)
_SKIP = {"script", "style", "noscript", "iframe", "template", "svg", "head", "title"}
_ASIDE = {"nav", "aside", "header", "footer"}
_BLOCK = {
    "address", "article", "blockquote", "body", "dd", "details", "dialog", "div", "dl",
    "dt", "fieldset", "figcaption", "figure", "form", "hr", "li", "main", "ol", "p",
    "pre", "section", "summary", "ul", *_ASIDE,
}  # fmt: skip
_HEADINGS = {f"h{n}": n for n in range(1, 7)}
_PUBLISHER_META = (
    ("property", "og:site_name"),
    ("name", "publisher"),
    ("name", "dc.publisher"),
    ("name", "citation_publisher"),
)


@dataclass(frozen=True)
class Decoding:
    encoding: str
    basis: str  # bom | http_header | meta | utf8_content | utf8_default | utf8_fallback
    declared: dict[str, str | None]
    problems: tuple[str, ...]
    replacements: int

    @property
    def degraded(self) -> bool:
        return self.replacements > 0

    def record(self) -> dict[str, Any]:
        return {**asdict(self), "problems": list(self.problems), "degraded": self.degraded}


@dataclass(frozen=True)
class Span:
    """A structural element of the text: ``text[start:end]``."""

    kind: str  # heading | table | table_caption | table_header | table_section
    start: int
    end: int
    level: int = 0  # heading level
    table: int = -1  # table index, for the table and its parts

    def record(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Anchor:
    """A hyperlink: ``href`` as written; its anchor text is ``text[start:end]``."""

    href: str
    start: int
    end: int
    navigation: bool = False


@dataclass(frozen=True)
class HtmlDocument:
    text: str
    title: str | None
    publisher: str | None
    decoding: Decoding
    spans: tuple[Span, ...] = field(default_factory=tuple)
    links: tuple[Anchor, ...] = field(default_factory=tuple)
    base_href: str | None = None

    def structure(self) -> dict[str, Any]:
        return {"method": STRUCTURE_METHOD, "spans": [s.record() for s in self.spans]}


def codec_for(label: str | None) -> str | None:
    """The Python codec for an encoding label, or None when the label is unknown."""
    if not label:
        return None
    name = label.strip().strip("\"'").lower()
    name = _ALIASES.get(name, name)
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def declared_encodings(raw: bytes, content_type: str | None) -> dict[str, str | None]:
    header = _HEADER_CHARSET.search(content_type or "")
    meta = _META_CHARSET.search(raw[:4096])
    bom = next((name for mark, name in _BOMS if raw.startswith(mark)), None)
    return {
        "bom": bom,
        "http_header": header.group(1) if header else None,
        "meta": meta.group(1).decode("ascii", "replace") if meta else None,
    }


def _strict(raw: bytes, codec: str) -> str | None:
    try:
        return raw.decode(codec)
    except UnicodeDecodeError:
        return None


def _replacing(raw: bytes, codec: str) -> tuple[str, int]:
    text = raw.decode(codec, errors="replace")
    return text, text.count("�") - _literal_replacements(raw, codec)


def _literal_replacements(raw: bytes, codec: str) -> int:
    """U+FFFD characters that were genuinely in the source, not produced by decoding."""
    return raw.decode(codec, errors="ignore").count("�")


def decode(raw: bytes, content_type: str | None = None) -> tuple[str, Decoding]:
    declared = declared_encodings(raw, content_type)
    problems: list[str] = []
    if declared["bom"]:
        codec = declared["bom"]
        body = raw[len(next(m for m, n in _BOMS if n == codec)) :]
        text, lost = _replacing(body, codec)
        return text, Decoding(codec, "bom", declared, (), lost)

    candidates: list[tuple[str, str]] = []
    for basis in ("http_header", "meta"):
        label = declared[basis]
        if label is None:
            continue
        named = codec_for(label)
        if named is None:
            problems.append(f"{basis} declares an unknown encoding {label!r}; ignored")
        elif named.startswith("utf-16"):
            # A byte stream without a BOM cannot be UTF-16 by declaration alone (WHATWG).
            problems.append(f"{basis} declares {label!r} without a byte-order mark; read as UTF-8")
            candidates.append((basis, "utf-8"))
        else:
            candidates.append((basis, named))
    codecs_named = {codec for _, codec in candidates}
    if len(codecs_named) > 1:
        problems.append(
            "conflicting declarations: "
            + ", ".join(f"{basis}={codec}" for basis, codec in candidates)
        )
        if "utf-8" in codecs_named and _strict(raw, "utf-8") is not None:
            basis = next(b for b, c in candidates if c == "utf-8")
            problems.append(f"bytes are valid UTF-8; used the {basis} declaration")
            return raw.decode("utf-8"), Decoding("utf-8", basis, declared, tuple(problems), 0)

    utf8 = _strict(raw, "utf-8")
    if candidates and "utf-8" not in codecs_named and utf8 is not None and not raw.isascii():
        # Legacy single-byte text is practically never valid multi-byte UTF-8.
        problems.append(
            "declared " + ", ".join(sorted(codecs_named)) + " but the bytes are valid "
            "multi-byte UTF-8; read as UTF-8"
        )
        return utf8, Decoding("utf-8", "utf8_content", declared, tuple(problems), 0)
    for basis, codec in candidates:
        strict = _strict(raw, codec)
        if strict is not None:
            return strict, Decoding(codec, basis, declared, tuple(problems), 0)
        problems.append(f"bytes are not valid {codec} as declared by {basis}")
    if candidates:
        basis, codec = candidates[0]
        text, lost = _replacing(raw, codec)
        return text, Decoding(codec, basis, declared, tuple(problems), lost)

    if utf8 is not None:
        return utf8, Decoding("utf-8", "utf8_default", declared, tuple(problems), 0)
    problems.append("no usable encoding declaration and the bytes are not valid UTF-8")
    text, lost = _replacing(raw, "utf-8")
    return text, Decoding("utf-8", "utf8_fallback", declared, tuple(problems), lost)


def looks_like_html(raw: bytes, content_type: str | None) -> bool:
    if "html" in (content_type or "").lower():
        return True
    head = raw[:1024].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html")) or b"<html" in head


# --------------------------------------------------------------------------- structure


class _Text:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.last = ""

    def _add(self, value: str) -> None:
        if value:
            self.parts.append(value)
            self.length += len(value)
            self.last = value[-1]

    def words(self, value: str) -> None:
        words = " ".join(value.split())
        if not words:
            return
        if self.length and self.last not in " \n":
            self._add(" ")
        self._add(words)

    def literal(self, value: str) -> None:
        self._add(value)

    def newline(self) -> None:
        if self.length and self.last != "\n":
            self._add("\n")

    def value(self) -> str:
        return "".join(self.parts).rstrip("\n")


class _Builder:
    def __init__(self) -> None:
        self.out = _Text()
        self.spans: list[Span] = []
        self.links: list[Anchor] = []
        self.tables = 0

    def walk(self, node: Tag, aside: bool) -> None:
        for child in node.children:
            if isinstance(child, (Comment, CData, Declaration, Doctype, ProcessingInstruction)):
                continue
            if isinstance(child, NavigableString):
                self.out.words(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            self.element(child, aside)

    def element(self, tag: Tag, aside: bool) -> None:
        name = tag.name
        if name in _SKIP:
            return
        inner = aside or name in _ASIDE or tag.get("role") == "navigation"
        if name == "br":
            self.out.newline()
        elif name == "a" and _href(tag) is not None:
            spaced = self.out.length > 0 and self.out.last not in " \n"
            begin = self.out.length
            self.walk(tag, inner)
            start = min(begin + spaced, self.out.length) if self.out.length > begin else begin
            self.links.append(Anchor(_href(tag) or "", start, self.out.length, inner))
        elif name in _HEADINGS:
            self.out.newline()
            start = self.out.length
            self.walk(tag, inner)
            if not inner and self.out.length > start:
                self.spans.append(Span("heading", start, self.out.length, level=_HEADINGS[name]))
            self.out.newline()
        elif name == "table":
            self.table(tag, inner)
        elif name in _BLOCK:
            self.out.newline()
            self.walk(tag, inner)
            self.out.newline()
        else:
            self.walk(tag, inner)

    def table(self, table: Tag, aside: bool) -> None:
        index = self.tables
        self.tables += 1
        self.out.newline()
        start = self.out.length
        caption = table.find("caption", recursive=False)
        if isinstance(caption, Tag):
            self.out.newline()
            begin = self.out.length
            self.out.words(caption.get_text(" ", strip=True))
            if self.out.length > begin and not aside:
                self.spans.append(Span("table_caption", begin, self.out.length, table=index))
            self.out.newline()
        rows = []
        for row in table.find_all("tr"):
            if row.find_parent("table") is not table:
                continue  # a nested table's row; flattened into its cell
            cells = [c for c in row.find_all(["td", "th"], recursive=False)]
            texts = [" ".join(c.get_text(" ", strip=True).split()) for c in cells]
            if any(texts):
                rows.append((row, cells, texts))
        width = max((sum(_colspan(c) for c in cells) for _, cells, _ in rows), default=0)
        seen = {"header": False, "data": False}
        kinds = []
        for row, cells, texts in rows:
            kind = _row_kind(row, cells, texts, width, seen)
            if kind in seen:
                seen[kind] = True
            kinds.append(kind)
        # A label above the first data row is a title only when column headings follow
        # it; when data follows directly, it labels that block like any section row.
        following = "data"
        for i in range(len(kinds) - 1, -1, -1):
            if kinds[i] == "table_caption" and following == "data":
                kinds[i] = "table_section"
            if kinds[i] in {"header", "data"}:
                following = kinds[i]
        for (_, cells, texts), kind in zip(rows, kinds, strict=True):
            label = kind in {"table_caption", "table_section"} and sum(map(bool, texts)) == 1
            self.out.newline()
            begin = self.out.length
            self.out.literal(next(t for t in texts if t) if label else " | ".join(texts))
            end = self.out.length
            self.out.newline()
            self._cell_links(cells, texts, begin, label, aside)
            if kind != "data" and not aside:
                name = "table_header" if kind == "header" else kind
                self.spans.append(Span(name, begin, end, table=index))
        self.out.newline()
        if self.out.length > start and not aside:
            self.spans.append(Span("table", start, self.out.length, table=index))

    def _cell_links(
        self, cells: list[Tag], texts: list[str], begin: int, label: bool, aside: bool
    ) -> None:
        """Links inside table cells, located in the row as it was written."""
        offset = begin
        for cell, text in zip(cells, texts, strict=True):
            if label and not text:
                continue
            cursor = 0
            for anchor in cell.find_all("a"):
                href = _href(anchor)
                if href is None:
                    continue
                words = " ".join(anchor.get_text(" ", strip=True).split())
                found = text.find(words, cursor) if words else -1
                if found < 0:
                    self.links.append(Anchor(href, offset, offset + len(text), aside))
                    continue
                cursor = found + len(words)
                self.links.append(Anchor(href, offset + found, offset + cursor, aside))
            offset += len(text) + (0 if label else len(" | "))


def _href(tag: Tag) -> str | None:
    value = tag.get("href")
    href = " ".join(str(value).split()) if isinstance(value, str) else ""
    return href or None


def _row_kind(
    row: Tag, cells: list[Tag], texts: list[str], width: int, seen: dict[str, bool]
) -> str:
    """Classify a row: ``header`` (column headings), ``data``, or a label row.

    A row with a single label across a wider table is a caption when it comes
    before the column headings, and a section row (in force until the next one)
    once headings or data have begun. Other all-heading rows are column headings
    before the first data row and section rows after it.
    """
    in_head = row.find_parent("thead") is not None
    all_th = all(c.name == "th" for c in cells)
    filled = [c for c, t in zip(cells, texts, strict=True) if t]
    label = width > 1 and len(filled) == 1  # one label across a wider table
    if label:
        return "table_section" if seen["header"] or seen["data"] else "table_caption"
    if (in_head or all_th) and not seen["data"]:
        return "header"
    if all_th:
        return "table_section"
    return "data"


def _colspan(cell: Tag) -> int:
    try:
        return int(str(cell.get("colspan") or 1))
    except ValueError:
        return 1


def _publisher(soup: BeautifulSoup) -> str | None:
    for attribute, value in _PUBLISHER_META:
        for meta in soup.find_all("meta"):
            if str(meta.get(attribute) or "").lower() == value:
                content = " ".join(str(meta.get("content") or "").split())
                if content:
                    return content
    return None


def parse_html(raw: bytes, content_type: str | None = None) -> HtmlDocument:
    text, decoding = decode(raw, content_type)
    soup = BeautifulSoup(text, "html.parser")
    title_tag = soup.find("title")
    title = " ".join(title_tag.get_text(" ").split()) if isinstance(title_tag, Tag) else ""
    builder = _Builder()
    root = soup.body if isinstance(soup.body, Tag) else soup
    builder.walk(root, aside=False)
    body = builder.out.value()  # never starts with a newline, so offsets hold
    spans = tuple(sorted(builder.spans, key=lambda s: (s.start, -s.end)))
    links = tuple(
        Anchor(a.href, min(a.start, len(body)), min(a.end, len(body)), a.navigation)
        for a in builder.links
    )
    base = soup.find("base")
    base_href = _href(base) if isinstance(base, Tag) else None
    return HtmlDocument(body, title or None, _publisher(soup), decoding, spans, links, base_href)
