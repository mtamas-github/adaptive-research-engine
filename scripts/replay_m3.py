"""Phase 4: replay the historical M3 corpus through the pipeline writer.

Runs only against a database marked ``are:disposable-test-database`` (a copy of
production made for the replay), never against production itself.

    uv run python scripts/replay_m3.py --database-url URL --fake
    uv run --env-file .env python scripts/replay_m3.py --database-url URL --allow-paid --max-usd 2

Steps: map the M3 claims' requirement ids to the brief's criteria, run the
pipeline in synthesis-only mode (the writer is the only model role), then report
spend reconciliation and repeated statements.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import re
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "pipeline"))

from pipeline_fakes import FakeWeb, ScriptedModel, write_per_evidence  # noqa: E402

from research_engine.config import Settings, load_configuration  # noqa: E402
from research_engine.db.models import (  # noqa: E402
    AgentExecution,
    Claim,
    ResearchTask,
    SourcePassage,
    UsageRecord,
)
from research_engine.db.session import Database  # noqa: E402
from research_engine.pipeline.adapters import OpenAIModel  # noqa: E402
from research_engine.pipeline.brief import Brief, Criterion, Limits, Mode  # noqa: E402
from research_engine.pipeline.brief_file import DEFAULT_MODELS  # noqa: E402
from research_engine.pipeline.corpus import criterion_key  # noqa: E402
from research_engine.pipeline.loop import Deps, run  # noqa: E402
from research_engine.pipeline.outcome import RunOutcome  # noqa: E402
from research_engine.pipeline.policy import policy_from_config  # noqa: E402

M3_PROJECT = uuid.UUID("9e0f52f8-bfc1-48c4-a64b-15b542fbb759")
# The model assignment M3 actually ran with (its writer was terra_medium).
M3_PROFILE = "m3-hungary-crop-yields-and-drought"
MARKER = "are:disposable-test-database"


async def require_disposable(db: Database) -> None:
    async with db.engine.connect() as connection:
        marker = await connection.scalar(
            text(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname = current_database()"
            )
        )
    if marker != MARKER:
        raise SystemExit(f"Refusing: the database is not marked {MARKER!r}")


async def m3_brief(db: Database, max_usd: Decimal) -> Brief:
    async with db.transaction() as session:
        task = await session.scalar(
            select(ResearchTask).where(ResearchTask.project_id == M3_PROJECT).limit(1)
        )
    if task is None:
        raise SystemExit("M3 project task not found in this database")
    original = task.provenance["effective_research_brief"]
    criteria = tuple(
        Criterion(f"c{i}", requirement)
        for i, requirement in enumerate(original["evidence_requirements"], 1)
    )
    config = load_configuration(ROOT / "config", M3_PROFILE)
    return Brief(
        project_id=M3_PROJECT,
        question=original["question"],
        criteria=criteria,
        required_languages=tuple(original["methodology"]["required_search_languages"]),
        jurisdiction="Hungary",
        source_policy=policy_from_config(config.acquisition, frozenset()),
        limits=Limits(max_usd=max_usd, max_active_seconds=1800),
        mode=Mode.SYNTHESIS_ONLY,
    )


async def map_claims(db: Database, brief: Brief) -> int:
    """req-N becomes the key of criterion cN. Idempotent."""
    keys = {f"req-{c.criterion_id[1:]}": criterion_key(c) for c in brief.criteria}
    mapped = 0
    async with db.transaction() as session:
        for claim in await session.scalars(select(Claim).where(Claim.project_id == M3_PROJECT)):
            ids = claim.provenance.get("requirement_ids", [])
            claim.provenance = {
                **claim.provenance,
                "criterion_keys": [keys[i] for i in ids if i in keys],
            }
            mapped += 1
        # The old engine extracted every permitted passage; record that in the new form.
        for passage in await session.scalars(
            select(SourcePassage).where(
                SourcePassage.project_id == M3_PROJECT, SourcePassage.text.is_not(None)
            )
        ):
            passage.provenance = {**passage.provenance, "extracted_for": sorted(keys.values())}
    return mapped


async def reconcile(db: Database, outcome: RunOutcome) -> dict[str, Any]:
    async with db.transaction() as session:
        usage = (
            await session.execute(
                select(
                    UsageRecord.cost_kind,
                    func.count(),
                    func.coalesce(func.sum(UsageRecord.cost), 0),
                    func.coalesce(func.sum(UsageRecord.input_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.output_tokens), 0),
                )
                .where(UsageRecord.run_id == outcome.run_id)
                .group_by(UsageRecord.cost_kind)
            )
        ).all()
        dispatches = (
            await session.execute(
                select(AgentExecution.agent, AgentExecution.status, AgentExecution.model).where(
                    AgentExecution.run_id == outcome.run_id
                )
            )
        ).all()
    reported = sum((Decimal(r[2]) for r in usage if r[0] == "reported"), Decimal(0))
    estimated = sum((Decimal(r[2]) for r in usage if r[0] == "estimated"), Decimal(0))
    return {
        "usage_rows": [
            {"kind": k, "rows": n, "cost": str(c), "input_tokens": i, "output_tokens": o}
            for k, n, c, i, o in usage
        ],
        "dispatches": [{"agent": a, "status": s, "model": m} for a, s, m in dispatches],
        "ledger_spend": str(outcome.spend_usd),
        "ledger_charged": str(outcome.charged_exposure_usd),
        "reconciled": reported == outcome.spend_usd and estimated == outcome.charged_exposure_usd,
        "every_dispatch_settled": sum(r[1] for r in usage) == len(dispatches),
    }


def repetition(markdown: str) -> dict[str, Any]:
    findings = markdown.split("## Criteria")[0]
    statements = [
        re.sub(r"(\[\d+\])+$", "", line[2:]).strip()
        for line in findings.splitlines()
        if line.startswith("- ")
    ]
    normal = [" ".join(s.lower().split()) for s in statements]
    exact = len(normal) - len(set(normal))
    near = [
        (a[:80], b[:80])
        for i, a in enumerate(normal)
        for b in normal[i + 1 :]
        if a != b and difflib.SequenceMatcher(None, a, b).ratio() > 0.9
    ]
    return {"statements": len(statements), "exact_repeats": exact, "near_repeats": near}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fake", action="store_true", help="Scripted writer; no paid calls")
    mode.add_argument("--allow-paid", action="store_true", help="Real writer model")
    parser.add_argument("--max-usd", type=Decimal, default=Decimal("2"))
    args = parser.parse_args()

    db = Database(args.database_url)
    try:
        await require_disposable(db)
        brief = await m3_brief(db, args.max_usd)
        print(f"Mapped {await map_claims(db, brief)} claims to {len(brief.criteria)} criteria")
        config = load_configuration(ROOT / "config", M3_PROFILE)
        profiles = {role: config.models[config.agents[a]] for role, a in DEFAULT_MODELS.items()}
        model = (
            ScriptedModel({"writer": write_per_evidence()})
            if args.fake
            else OpenAIModel({"writer": profiles["writer"]})
        )
        settings = Settings()
        deps = Deps(
            db=db,
            storage_dir=settings.storage_dir,
            profiles=profiles,
            model=model,
            search=FakeWeb(),
            fetch=FakeWeb(),
        )
        outcome = await run(brief, deps)
        report = ROOT / "artifacts" / "pipeline" / f"m3-replay-{outcome.run_id}.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(outcome.report_markdown)
        print(outcome.summary())
        print(f"Report: {report}")
        checks = {
            "reconciliation": await reconcile(db, outcome),
            "repetition": repetition(outcome.report_markdown),
        }
        print(json.dumps(checks, indent=2))
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
