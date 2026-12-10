"""Fetch already-retained URLs again and retain them as new document versions. No model call.

    uv run python scripts/reretain_known.py --database-url URL \
        --brief config/acceptance/m3.yaml --url https://... [--url ...] \
        [--retained-in PROJECT_ID]

Used to validate the corrected reading (declared encodings, structure) on
documents a project already holds. Discovery never fetches a retained URL again,
so this calls the retention stage directly:

- only URLs already retained are accepted: by the brief's project, or by the
  project named with ``--retained-in`` (to start an isolated project from
  pages another project holds; the bytes are fetched again, never copied);
- fetches go through the brief's reviewed source policy, hop by hop, and are
  admitted and recorded as dispatches of a run of their own (fetches cost nothing);
- the same bytes read by the new text method form a new document version, so
  earlier versions, passages, evidence and verdicts are untouched;
- the run is finished with stop reason ``retention_only``.

Only a database marked ``are:disposable-test-database`` is written.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from replay_m3 import require_disposable  # noqa: E402

from research_engine.config import load_configuration  # noqa: E402
from research_engine.db.models import AcquisitionDocument, Source  # noqa: E402
from research_engine.db.session import Database  # noqa: E402
from research_engine.pipeline.adapters import SafeFetch  # noqa: E402
from research_engine.pipeline.brief import Mode  # noqa: E402
from research_engine.pipeline.brief_file import load_brief  # noqa: E402
from research_engine.pipeline.corpus import Corpus  # noqa: E402
from research_engine.pipeline.discovery import Candidate, Query  # noqa: E402
from research_engine.pipeline.ledger import Ledger  # noqa: E402
from research_engine.pipeline.repository import Repository  # noqa: E402
from research_engine.pipeline.retain import retain  # noqa: E402
from research_engine.pipeline.stage import Stage  # noqa: E402


class NoSearch:
    async def search(self, query: str, *, language: str, jurisdiction: str | None) -> Any:
        raise AssertionError("retention only: no search")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--brief", required=True)
    parser.add_argument("--url", action="append", required=True)
    parser.add_argument("--retained-in", help="project that already holds the URLs")
    args = parser.parse_args()
    config = load_configuration(ROOT / "config", None)
    loaded = load_brief(Path(args.brief), config)
    brief = dataclasses.replace(loaded.brief, mode=Mode.RETAINED_ONLY)
    db = Database(args.database_url)
    try:
        await require_disposable(db)
        async with db.transaction() as session:
            titles = dict(
                (
                    await session.execute(
                        select(Source.canonical_url, Source.title)
                        .join(AcquisitionDocument, AcquisitionDocument.source_id == Source.id)
                        .where(Source.project_id == (args.retained_in or brief.project_id))
                    )
                ).all()
            )
        unknown = [u for u in args.url if u not in titles]
        if unknown:
            raise SystemExit(f"Not retained in the named project: {unknown}")

        repo = Repository(db)
        run = await repo.open(brief)
        ledger = Ledger(brief.limits, totals=run.totals, active_seconds=run.active_seconds)
        stage = Stage(
            brief,
            run,
            repo,
            Corpus(db, ROOT / "projects"),
            ledger,
            None,  # type: ignore[arg-type]  # no model call is made
            NoSearch(),
            SafeFetch(brief.source_policy),
        )
        query = Query("re-retrieval of a retained URL", brief.required_languages[0], ())
        summary = await retain(stage, [Candidate(u, titles[u], query) for u in args.url])
        result = {
            "documents": summary.documents,
            "passages": summary.passages,
            "withheld": summary.withheld,
            "denied": summary.denied,
            "failed": summary.failed,
            "urls": args.url,
            "spend_usd": str(ledger.totals.spent + ledger.totals.charged),
        }
        await repo.finish(run, "retention_only", {"retention_only": result}, ledger.active_seconds)
        assert ledger.totals.spent + ledger.totals.charged == Decimal(0)
        print(f"run {run.run_id}: {result}")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
