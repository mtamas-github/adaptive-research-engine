"""Shared helpers for pipeline scenarios: a brief, boundary fakes and the harness.

Scenario modules are strict xfail on NotImplementedError until phase 3 implements
``pipeline.loop.run``; an unexpected pass fails, so the marker gets removed.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pipeline_fakes import (
    FakeWeb,
    ScriptedModel,
    assess_from_evidence,
    extract_each_passage,
    html,
    plan_queries,
    verify_all,
    write_per_evidence,
)

from research_engine.config import ModelProfile
from research_engine.db.models import ResearchProject
from research_engine.db.session import Database
from research_engine.pipeline.boundary import Role
from research_engine.pipeline.brief import Brief, Criterion, Limits, Mode, SourcePolicy
from research_engine.pipeline.loop import Deps

PHASE_3 = [pytest.mark.integration]
ROLES: tuple[Role, ...] = ("planner", "extractor", "verifier", "assessor", "writer")
PERMITTED = "stats.example.gov"
DENIED = "bank.example.com"
LOANS = f"https://{PERMITTED}/loans"
HITEL = f"https://{PERMITTED}/hitel"


def profile(price_per_million: float = 0.1, **overrides: Any) -> ModelProfile:
    values: dict[str, Any] = {
        "provider": "openai",
        "model": "fictional-offline",
        "api_key_env": "OFFLINE_UNUSED",
        "input_per_million": price_per_million,
        "output_per_million": price_per_million,
        "max_output_tokens": 4096,
        "max_context_chars": 60_000,
        "timeout": 30,
        "retries": 2,
    }
    return ModelProfile(**{**values, **overrides})


def handlers(**overrides: Any) -> dict[str, Any]:
    """The default script: every stage succeeds. Override one role per scenario."""
    return {
        "planner": plan_queries(("agricultural loan terms", "en")),
        "extractor": extract_each_passage(),
        "verifier": verify_all(),
        "assessor": assess_from_evidence(),
        "writer": write_per_evidence(),
        **overrides,
    }


def two_page_web() -> FakeWeb:
    """One permitted page per required language, each relevant to both criteria."""
    return FakeWeb(
        pages={
            LOANS: html("Loans", "The programme offers loans up to 50 million HUF [c1] [c2]."),
            HITEL: html("Hitel", "A program legfeljebb 50 millió forint hitelt kínál [c1] [c2]."),
        },
        results_by_language={"en": [LOANS], "hu": [HITEL]},
    )


@dataclass
class Harness:
    database: Database
    project: ResearchProject
    storage: Path

    def brief(
        self,
        *,
        mode: Mode = Mode.FULL,
        criteria: tuple[str, ...] = ("Fixture criterion 1", "Fixture criterion 2"),
        project: ResearchProject | None = None,
        **limits: Any,
    ) -> Brief:
        return Brief(
            project_id=(project or self.project).id,
            question="What agricultural financing is available, and on what terms?",
            criteria=tuple(Criterion(f"c{i}", text) for i, text in enumerate(criteria, 1)),
            required_languages=("en", "hu"),
            jurisdiction="Hungary",
            source_policy=SourcePolicy(
                permitted_hosts=frozenset({PERMITTED}), denied_hosts=frozenset({DENIED})
            ),
            limits=replace(Limits(max_usd=Decimal("2"), max_active_seconds=600), **limits),
            mode=mode,
        )

    def deps(
        self,
        model: ScriptedModel,
        web: FakeWeb,
        *,
        price: float = 0.1,
        profiles: dict[Role, dict[str, Any]] | None = None,
    ) -> Deps:
        return Deps(
            db=self.database,
            storage_dir=self.storage,
            profiles={role: profile(price, **(profiles or {}).get(role, {})) for role in ROLES},
            model=model,
            search=web,
            fetch=web,
        )

    async def cancel_unfinished(self) -> None:
        """A person cancels the project's unfinished executions (``run cancel``), as
        they must before starting another."""
        from sqlalchemy import select

        from research_engine.db.models import ResearchRun
        from research_engine.pipeline.investigations import cancel

        async with self.database.transaction() as session:
            rows = (
                await session.scalars(
                    select(ResearchRun)
                    .where(
                        ResearchRun.project_id == self.project.id,
                        ResearchRun.status.in_(("created", "running", "paused", "review")),
                    )
                    .with_for_update()
                )
            ).all()
            for row in rows:
                await cancel(session, row)

    async def expire_leases(self) -> None:
        """The drivers of this project's runs stopped (crashed) and their leases ran out."""
        from sqlalchemy import func, update

        from research_engine.db.models import ResearchRun

        async with self.database.transaction() as session:
            await session.execute(
                update(ResearchRun)
                .where(ResearchRun.project_id == self.project.id, ResearchRun.owner.is_not(None))
                .values(owner_expires_at=func.now() - func.make_interval(0, 0, 0, 0, 0, 0, 1))
            )


async def acquire_without_processing(harness: Harness) -> tuple[ScriptedModel, FakeWeb, Any]:
    """A full run whose research dispatch allowance ends after planning.

    Search and fetch still run (they are not model dispatches), so permitted
    documents are retained, but nothing is extracted. Used to set up retained work.
    """
    from research_engine.pipeline.loop import run

    model, web = ScriptedModel(handlers()), two_page_web()
    brief = harness.brief(max_model_dispatches=9, report_dispatches=8)
    outcome = await run(brief, harness.deps(model, web))
    return model, web, outcome
