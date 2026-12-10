"""Show extractor passage inputs before and after the context corrections. No model call.

    uv run python scripts/context_preview.py --database-url URL --project ID \
        --url-like '%mez0018%' --out docs/acceptance/reports/x.md

Two parts:

1. Retained passages of a project (read-only; only a database marked
   ``are:disposable-test-database`` is read): the passage block as it was sent,
   and as it is now built from the same stored rows.
2. A synthetic ISO-8859-2 table page, read the old way (UTF-8 with replacement,
   flattened text) and the corrected way (declared encoding, rows and structure),
   cut into passages exactly as retention cuts them.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests" / "pipeline"))

from replay_m3 import require_disposable  # noqa: E402
from test_source_context import tables_html  # noqa: E402

from research_engine.db.models import Source, SourcePassage  # noqa: E402
from research_engine.db.session import Database  # noqa: E402
from research_engine.pipeline.context import _Passage, context_at, source_context  # noqa: E402
from research_engine.pipeline.corpus import segments  # noqa: E402
from research_engine.services.html_document import parse_html  # noqa: E402

CUT = 260


def short(value: dict[str, Any]) -> dict[str, Any]:
    out = dict(value)
    if len(out.get("text", "")) > CUT:
        out["text"] = out["text"][:CUT] + f" … [{len(value['text'])} characters]"
    return out


def block(title: str, value: object) -> str:
    return f"**{title}**\n\n```json\n{json.dumps(value, ensure_ascii=False, indent=2)}\n```\n"


async def retained(url: str, project: uuid.UUID, like: str, limit: int) -> str:
    db = Database(url)
    try:
        await require_disposable(db)
        async with db.transaction() as session:
            rows = list(
                await session.execute(
                    select(SourcePassage)
                    .join(Source, Source.id == SourcePassage.source_id)
                    .where(SourcePassage.project_id == project, Source.canonical_url.like(like))
                    .order_by(SourcePassage.created_at, SourcePassage.start_offset)
                )
            )
        passages = [r[0] for r in rows if r[0].text is not None][:limit]
        found = await source_context(db, project, [p.id for p in passages])
        wire = found.wire([p.id for p in passages])
        before = [short({"ref": f"P{i}", "text": p.text}) for i, p in enumerate(passages, 1)]
        after = {
            "documents": wire.blocks,
            "context": wire.context,
            "passages": [
                short(
                    {
                        "ref": f"P{i}",
                        "document": wire.passage_refs[p.id][0],
                        "locator": p.locator,
                        "context": wire.passage_refs[p.id][1],
                        "text": p.text,
                    }
                )
                for i, p in enumerate(passages, 1)
            ],
        }
        return block("Before", {"passages": before}) + "\n" + block("After", after)
    finally:
        await db.close()


def synthetic() -> str:
    raw = tables_html().encode("iso-8859-2")
    content_type = "text/html; charset=ISO-8859-2"
    old_text = BeautifulSoup(raw.decode("utf-8", errors="replace"), "html.parser").get_text(
        " ", strip=True
    )
    old = segments(old_text)
    parsed = parse_html(raw, content_type)
    new = [
        _Passage(uuid.uuid4(), a, b, f"characters {a}:{b}", t) for a, b, t in segments(parsed.text)
    ]
    spans = [s.record() for s in parsed.spans]
    chosen = new[1]
    items = context_at(uuid.uuid4(), spans, chosen.start, new)
    before = {"passages": [short({"ref": "P1", "text": old[1][2]})]}
    after = {
        "documents": [
            {
                "ref": "D1",
                "url": "https://stats.example.gov/tables",
                "title": parsed.title,
                "title_basis": "document",
                "publisher": parsed.publisher,
                "publisher_basis": "document",
                "text_quality": {
                    "decoding": f"{parsed.decoding.encoding} ({parsed.decoding.basis})",
                    "replacement_characters": parsed.text.count("�"),
                },
            }
        ],
        "context": [i.wire(f"C{n}", "D1") for n, i in enumerate(items, 1)],
        "passages": [
            short(
                {
                    "ref": "P1",
                    "document": "D1",
                    "locator": chosen.locator,
                    "context": [f"C{n}" for n in range(1, len(items) + 1)],
                    "text": chosen.text or "",
                }
            )
        ],
    }
    return (
        f"Old reading: {old_text.count(chr(0xFFFD))} replacement characters, "
        f"{len(old)} passages. Corrected reading: {parsed.decoding.encoding} "
        f"({parsed.decoding.basis}), {parsed.text.count(chr(0xFFFD))} replacement "
        f"characters, {len(new)} passages. The second passage of each:\n\n"
        + block("Before", before)
        + "\n"
        + block("After", after)
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--url-like", required=True)
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    text = (
        "## Retained passages (project, read-only)\n\n"
        + await retained(args.database_url, uuid.UUID(args.project), args.url_like, args.limit)
        + "\n## Synthetic ISO-8859-2 table page\n\n"
        + synthetic()
    )
    Path(args.out).write_text(text)
    print(f"-> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
