"""Re-render a finished pipeline report from its stored writer output. No model call.

    uv run python scripts/rerender_phase5.py --database-url URL --run RUN_ID \
        --brief config/acceptance/financing.yaml --out docs/acceptance/reports/x.md

Before rendering, the script proves the labels still mean what the writer saw. It
rebuilds the request in the format sent at the time, without claim dates or a
reference date, and with the writer prompt of the given commit. It then checks
that the request's call identity equals the identity stored with the writer
dispatch. If they differ, it refuses to render.

Refusal reasons are re-derived with the current source policy, as a new run would
record them. Only a database marked ``are:disposable-test-database`` is read.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from replay_m3 import require_disposable  # noqa: E402

from research_engine.agents.answers import ResearchNarrative  # noqa: E402
from research_engine.config import load_configuration  # noqa: E402
from research_engine.db.models import AgentExecution, ResearchRun  # noqa: E402
from research_engine.db.session import Database  # noqa: E402
from research_engine.pipeline.brief_file import load_brief  # noqa: E402
from research_engine.pipeline.caller import digest  # noqa: E402
from research_engine.pipeline.corpus import Corpus  # noqa: E402
from research_engine.pipeline.knowledge import Knowledge  # noqa: E402
from research_engine.pipeline.loop import policy_hash  # noqa: E402
from research_engine.pipeline.outcome import from_json  # noqa: E402
from research_engine.pipeline.policy import decide  # noqa: E402
from research_engine.pipeline.write import Facts, entries, labelled, render, sections_from  # noqa: E402


def request_at_the_time(brief, group):  # type: ignore[no-untyped-def]
    labels = [f"E{i}" for i in range(1, len(group) + 1)]
    return {
        "question": brief.question,
        "criteria": [{"id": c.criterion_id, "text": c.text} for c in brief.criteria],
        "evidence": [
            {
                "ref": label,
                "claim": entry[0].claim,
                "stance": entry[0].stance,
                "criterion_ids": list(dict.fromkeys(i for e in entry for i in e.criterion_ids)),
            }
            for label, entry in zip(labels, group, strict=True)
        ],
        "already_stated": [],
        "refs": dict.fromkeys(labels, "evidence"),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--brief", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--prompt-commit", default="7792f41")
    args = parser.parse_args()
    db = Database(args.database_url)
    try:
        await require_disposable(db)
        run_id = uuid.UUID(args.run)
        async with db.transaction() as session:
            run = await session.get(ResearchRun, run_id)
            writers = list(
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.run_id == run_id, AgentExecution.agent == "writer"
                    )
                )
            )
        if run is None or len(writers) != 1:
            raise SystemExit("Expected a finished run with exactly one writer dispatch")
        config = load_configuration(ROOT / "config", None)
        loaded = load_brief(Path(args.brief), config)
        brief = dataclasses.replace(loaded.brief, project_id=run.project_id)
        knowledge, corpus = Knowledge(db), Corpus(db, ROOT / "projects")
        group = entries(await knowledge.evidence(brief))

        profile = loaded.profiles["writer"]
        prompt = subprocess.run(
            ["git", "show", f"{args.prompt_commit}:src/research_engine/pipeline/prompts/writer.txt"],
            capture_output=True, text=True, check=True, cwd=ROOT,
        ).stdout
        identity = digest(
            {
                "project": str(run.project_id),
                "role": "writer",
                "model": [
                    profile.provider, profile.model, profile.temperature,
                    profile.reasoning_effort, profile.max_output_tokens,
                ],
                "prompt": digest(prompt),
                "schema": digest(ResearchNarrative.model_json_schema()),
                "policy": policy_hash(brief),
                "request": request_at_the_time(brief, group),
            }
        )
        stored = writers[0].output["identity"]
        if identity != stored:
            raise SystemExit(f"Labels cannot be re-bound: identity {identity} != stored {stored}")

        value = ResearchNarrative.model_validate_json(writers[0].output["text"])
        sections, rejected = sections_from(value, labelled(group))
        outcome = from_json(run.settings["outcome"])
        denials = {}
        for url, reason in (await corpus.denials(run.project_id)).items():
            now = decide(brief.source_policy, url)
            denials[url] = now.reason if not now.permitted else (
                f"{reason} (permitted under the corrected policy; not fetched in this run)"
            )
        facts = Facts(
            stop=outcome.stop.value,
            criteria=dict(outcome.criteria),
            searched=await knowledge.searched(run.project_id),
            denials=denials,
            unprocessed_passages=len(await corpus.unextracted(brief)),
            unverified_links=await knowledge.unverified_links(run.project_id),
            review_reason=outcome.review_reason,
            retained_documents=len(await corpus.retained_urls(run.project_id)),
        )
        Path(args.out).write_text(render(brief, sections, facts))
        lines = sum(len(s.lines) for s in sections)
        quals = sum(len(line.qualifications) for s in sections for line in s.lines)
        print(f"identity verified; {len(group)} evidence entries; {len(sections)} sections, "
              f"{lines} statements, {quals} qualifications, {rejected} rejected -> {args.out}")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
