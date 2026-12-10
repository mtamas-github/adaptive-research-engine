"""Decoding by declared encoding, HTML structure, and context selection (offline)."""

from __future__ import annotations

import uuid

import pytest

from research_engine.pipeline.context import MAX_CONTEXT_CHARS, _Passage, context_at
from research_engine.pipeline.corpus import segments
from research_engine.services.html_document import decode, parse_html
from research_engine.services.retrieval import extract_text

ACCENTED = "Árvíztűrő tükörfúrógép – „őszi” mérés"  # en dash and quotes exist in cp1250 only
LATIN2 = "Árvíztűrő tükörfúrógép - őszi mérés"


def page(body: str, *, charset_meta: str | None = None, title: str = "Cím") -> str:
    meta = f'<meta charset="{charset_meta}">' if charset_meta else ""
    return f"<html><head>{meta}<title>{title}</title></head><body>{body}</body></html>"


# --------------------------------------------------------------------------- decoding


@pytest.mark.parametrize(
    ("text", "encoding", "content_type", "meta", "basis"),
    [
        (ACCENTED, "utf-8", "text/html; charset=UTF-8", None, "http_header"),
        (ACCENTED, "utf-8", "text/html", "utf-8", "meta"),
        (LATIN2, "iso-8859-2", "text/html; charset=ISO-8859-2", None, "http_header"),
        (LATIN2, "iso-8859-2", "text/html", "latin2", "meta"),
        (ACCENTED, "cp1250", "text/html; charset=windows-1250", None, "http_header"),
        (ACCENTED, "cp1250", "text/html", "windows-1250", "meta"),
    ],
)
def test_declared_encodings_decode_exactly(text, encoding, content_type, meta, basis):
    raw = page(f"<p>{text}</p>", charset_meta=meta, title=text).encode(encoding)
    decoded, decoding = decode(raw, content_type)
    assert text in decoded and "�" not in decoded
    assert decoding.basis == basis and not decoding.degraded and not decoding.problems
    parsed = parse_html(raw, content_type)
    assert parsed.title == text and parsed.text == text


def test_a_byte_order_mark_wins():
    raw = "﻿".encode() + page(f"<p>{ACCENTED}</p>", charset_meta="iso-8859-2").encode()
    decoded, decoding = decode(raw, "text/html; charset=iso-8859-2")
    assert decoding.basis == "bom" and ACCENTED in decoded


def test_missing_declaration_requires_utf8_and_records_damage():
    clean, decoding = decode(page(f"<p>{ACCENTED}</p>").encode(), "text/html")
    assert decoding.basis == "utf8_default" and ACCENTED in clean

    legacy = page(f"<p>{LATIN2}</p>").encode("iso-8859-2")
    damaged, decoding = decode(legacy, "text/html")
    accented = sum(1 for ch in LATIN2 + "Cím" if ord(ch) > 127)
    assert decoding.basis == "utf8_fallback" and decoding.degraded
    assert decoding.replacements == accented == damaged.count("�")
    assert any("not valid UTF-8" in p for p in decoding.problems)


def test_unknown_labels_are_recorded_and_ignored():
    raw = page(f"<p>{LATIN2}</p>", charset_meta="iso-8859-2").encode("iso-8859-2")
    decoded, decoding = decode(raw, "text/html; charset=x-no-such-thing")
    assert decoding.basis == "meta" and LATIN2 in decoded
    assert any("unknown encoding 'x-no-such-thing'" in p for p in decoding.problems)


def test_conflicting_declarations_are_resolved_and_recorded():
    # Header says UTF-8, document says ISO-8859-2, bytes are ISO-8859-2.
    raw = page(f"<p>{LATIN2}</p>", charset_meta="iso-8859-2").encode("iso-8859-2")
    decoded, decoding = decode(raw, "text/html; charset=utf-8")
    assert decoding.basis == "meta" and LATIN2 in decoded and not decoding.degraded
    assert any(p.startswith("conflicting declarations") for p in decoding.problems)
    assert any("not valid utf-8 as declared by http_header" in p for p in decoding.problems)

    # Header says ISO-8859-2, document says UTF-8, bytes are UTF-8.
    raw = page(f"<p>{ACCENTED}</p>", charset_meta="utf-8").encode()
    decoded, decoding = decode(raw, "text/html; charset=iso-8859-2")
    assert decoding.basis == "meta" and ACCENTED in decoded
    assert any("valid UTF-8" in p for p in decoding.problems)


def test_a_legacy_declaration_on_utf8_bytes_is_recorded_as_wrong():
    raw = page(f"<p>{ACCENTED}</p>").encode()
    decoded, decoding = decode(raw, "text/html; charset=windows-1250")
    assert decoding.basis == "utf8_content" and ACCENTED in decoded
    assert decoding.problems


def test_undecodable_bytes_under_a_declaration_are_counted_not_dropped():
    raw = b"<html><head></head><body><p>ok \x81 \x83 ok</p></body></html>"  # undefined in cp1250
    decoded, decoding = decode(raw, "text/html; charset=windows-1250")
    assert decoding.encoding == "cp1250" and decoding.replacements == 2 and decoding.degraded
    assert decoded.count("�") == 2


def test_the_legacy_text_path_honours_meta_declarations():
    raw = page(f"<p>{LATIN2}</p>", charset_meta="iso-8859-2").encode("iso-8859-2")
    assert LATIN2 in extract_text(raw)


# --------------------------------------------------------------------------- structure


def two_tables() -> str:
    nav = "".join(f"<li><a href='#'>Kapcsolódó kiadvány {i}</a></li>" for i in range(60))
    first = "".join(
        f"<tr><th>{y}</th><td>{y % 97 * 11}</td><td>{y % 89 * 13}</td></tr>"
        for y in range(1900, 2026)
    )
    blocks = "".join(
        f"<tr><td colspan='3'>{label}</td></tr>"
        + "".join(
            f"<tr><th>{y}</th><td>{y % 7}</td><td>{y % 5}</td></tr>" for y in range(1900, 2026)
        )
        for label in ("Terület, ezer hektár", "Hozam, kg/hektár")
    )
    return (
        "<html><head><meta charset='iso-8859-2'><title>Példa táblák</title>"
        "<meta property='og:site_name' content='Példa Hivatal'></head><body>"
        f"<nav><h2>Menü</h2><ul>{nav}</ul></nav>"
        "<h1>Első tábla: éves érték [kg/egység]</h1><p>Leírás a tábláról.</p>"
        "<table><thead><tr><th>Év</th><th>Alma</th><th>Körte</th></tr></thead>"
        f"<tbody>{first}</tbody></table>"
        "<h1>Második tábla: mérések</h1>"
        "<table><caption>Mérések [tonna]</caption>"
        "<tr><th>Év</th><th>Szőlő</th><th>Szilva</th></tr>"
        f"{blocks}</table>"
        "<footer><h2>Lábléc</h2></footer></body></html>"
    )


def passages_of(text: str) -> list[_Passage]:
    return [
        _Passage(uuid.uuid4(), start, end, f"characters {start}:{end}", chunk)
        for start, end, chunk in segments(text)
    ]


def test_structure_keeps_accented_titles_units_and_headings():
    parsed = parse_html(two_tables().encode("iso-8859-2"), "text/html")
    assert parsed.title == "Példa táblák" and parsed.publisher == "Példa Hivatal"
    spans = {(s.kind, parsed.text[s.start : s.end]) for s in parsed.spans}
    assert ("heading", "Első tábla: éves érték [kg/egység]") in spans
    assert ("table_header", "Év | Alma | Körte") in spans
    assert ("table_caption", "Mérések [tonna]") in spans
    assert ("table_section", "Hozam, kg/hektár") in spans
    # Navigation and footer headings are text, not structure.
    assert not any(text in {"Menü", "Lábléc"} for kind, text in spans if kind == "heading")
    assert "\n1990 | " in parsed.text  # one row per line, cells separated


def test_continuation_passages_get_their_own_table_context_only():
    parsed = parse_html(two_tables().encode("iso-8859-2"), "text/html")
    spans = [s.record() for s in parsed.spans]
    tables = [s for s in parsed.spans if s.kind == "table"]
    passages = passages_of(parsed.text)
    assert len(passages) >= 3
    seen_inside = set()
    for passage in passages[1:]:
        items = context_at(uuid.uuid4(), spans, passage.start, passages)
        texts = [i.text for i in items]
        inside = next((t for t in tables if t.start < passage.start < t.end), None)
        for item in items:
            # Exact quotation of its own span, from the passages that cover it.
            assert item.text == parsed.text[item.start : item.end][: len(item.text)]
            assert all(loc.startswith("characters ") for _, loc in item.passages)
            assert item.end <= passage.end
        if inside is None:
            continue
        seen_inside.add(inside.table)
        if inside.table == 0:
            assert texts == ["Első tábla: éves érték [kg/egység]", "Év | Alma | Körte"]
        else:
            assert texts[:3] == ["Második tábla: mérések", "Mérések [tonna]", "Év | Szőlő | Szilva"]
            assert "Év | Alma | Körte" not in texts  # never the other table's headings
            # The section row in force is the latest one before the passage.
            latest = [
                s
                for s in parsed.spans
                if s.kind == "table_section" and s.table == 1 and s.start < passage.start
            ]
            if latest:
                assert texts[-1] == parsed.text[latest[-1].start : latest[-1].end]
    assert seen_inside == {0, 1}


def test_context_needing_withheld_text_is_never_sent():
    parsed = parse_html(two_tables().encode("iso-8859-2"), "text/html")
    spans = [s.record() for s in parsed.spans]
    passages = passages_of(parsed.text)
    header = next(s for s in parsed.spans if s.kind == "table_header" and s.table == 0)
    withheld = [
        _Passage(p.passage_id, p.start, p.end, p.locator, None)
        if p.start < header.end and p.end > header.start
        else p
        for p in passages
    ]
    later = next(p for p in passages if p.start > header.end and p.start < parsed.spans[-1].end)
    texts = [i.text for i in context_at(uuid.uuid4(), spans, later.start, withheld)]
    assert "Év | Alma | Körte" not in texts


def test_context_is_bounded():
    long_heading = "Fejléc " * 400
    html = (
        f"<html><body><h1>{long_heading}</h1><h2>{long_heading}</h2><h3>Rövid</h3>"
        + "<p>"
        + "szöveg " * 800
        + "</p></body></html>"
    )
    parsed = parse_html(html.encode(), "text/html; charset=utf-8")
    passages = passages_of(parsed.text)
    items = context_at(
        uuid.uuid4(), [s.record() for s in parsed.spans], passages[-1].start, passages
    )
    assert sum(len(i.text) for i in items) <= MAX_CONTEXT_CHARS
    assert items[0].truncated


def test_label_rows_below_headings_are_sections_and_above_them_captions():
    """A block label under the column headings applies only until the next one."""
    years = "".join(f"<th>{y}</th>" for y in range(2000, 2026))

    def block(label: str, spanning: bool) -> str:
        cell = (
            f"<td colspan='27'>{label}</td>"
            if spanning
            else f"<th>{label}</th>" + "<td></td>" * 26  # one filled cell among empty ones
        )
        rows = "".join(
            f"<tr><td>Egység {i}</td>"
            + "".join(f"<td>{i * y % 9973}</td>" for y in range(26))
            + "</tr>"
            for i in range(1, 31)
        )
        return f"<tr>{cell}</tr>{rows}"

    html = (
        "<html><head><meta charset='utf-8'></head><body><h1>Termelés területenként</h1>"
        "<table><thead><tr><th colspan='27'>Éves adatok [különböző mértékegységek]</th></tr>"
        f"<tr><th>Területi egység</th>{years}</tr></thead><tbody>"
        + block("Terület, hektár", spanning=True)
        + block("Termés, tonna", spanning=False)
        + "</tbody></table></body></html>"
    )
    parsed = parse_html(html.encode(), "text/html")
    kinds = {parsed.text[s.start : s.end]: s.kind for s in parsed.spans if s.kind != "table"}
    assert kinds["Éves adatok [különböző mértékegységek]"] == "table_caption"
    assert kinds["Terület, hektár"] == "table_section"
    assert kinds["Termés, tonna"] == "table_section"
    assert kinds["Területi egység | " + " | ".join(map(str, range(2000, 2026)))] == "table_header"

    spans = [s.record() for s in parsed.spans]
    passages = passages_of(parsed.text)
    second = parsed.text.index("Termés, tonna")
    later = [p for p in passages if p.start > second]
    assert later
    for passage in later:
        texts = [i.text for i in context_at(uuid.uuid4(), spans, passage.start, passages)]
        assert "Termés, tonna" in texts and "Terület, hektár" not in texts
        assert "Éves adatok [különböző mértékegységek]" in texts


def test_a_top_label_with_data_directly_below_is_a_section():
    """Column headings in a separate table: the data table starts with a block label."""
    rows = "".join(
        f"<tr><th>{y}</th><td>{y % 13}</td><td>{y % 7}</td></tr>" for y in range(1900, 2026)
    )
    html = (
        "<html><head><meta charset='utf-8'></head><body><h1>Két mérés</h1>"
        "<table><tr><th>Év</th><th>Alma</th><th>Körte</th></tr></table>"
        "<table><tr><td colspan='3'>Terület, ezer hektár</td></tr>"
        f"{rows}<tr><td colspan='3'>Hozam, kg/hektár</td></tr>{rows}</table></body></html>"
    )
    parsed = parse_html(html.encode(), "text/html")
    kinds = {parsed.text[s.start : s.end]: s.kind for s in parsed.spans if s.kind != "table"}
    assert kinds["Terület, ezer hektár"] == "table_section"
    assert kinds["Hozam, kg/hektár"] == "table_section"
    spans = [s.record() for s in parsed.spans]
    passages = passages_of(parsed.text)
    second = parsed.text.index("Hozam, kg/hektár")
    later = [p for p in passages if p.start > second]
    assert later
    for passage in later:
        texts = [i.text for i in context_at(uuid.uuid4(), spans, passage.start, passages)]
        assert "Hozam, kg/hektár" in texts and "Terület, ezer hektár" not in texts
        assert "Év | Alma | Körte" not in texts  # another table's headings are never used
