"""Deterministic test provider; never installed in production."""

from __future__ import annotations

from typing import Any

from research_engine.agents.schemas import (
    DecisionAnalysis,
    DomainProposal,
    PlannedQuestion,
    StrategicPlan,
    Synthesis,
)
from research_engine.config_base import StrictModel
from research_engine.providers.base import T
from research_engine.providers.openai import StructuredProvider


class SyntheticAgents(StructuredProvider):
    def __init__(self, *, review: bool = False, contradiction: bool = False) -> None:
        self.review = review
        self.contradiction = contradiction
        self.calls: list[str] = []

    async def generate(
        self, role: str, context: dict[str, Any], schema: type[T]
    ) -> tuple[T, dict[str, Any]]:
        self.calls.append(role)
        if schema is StrategicPlan:
            knowledge = context.get("knowledge", {})
            objectives = knowledge.get("objectives", [])
            initial = context.get("stage") == "initial" and not knowledge.get("tasks")
            result = StrategicPlan(
                strategy="Investigate independently, test alternatives and reassess each wave",
                rationale="Synthetic strategic planning fixture",
                domains=[
                    DomainProposal(
                        name="Technical validation", rationale="Discovered evidence need"
                    )
                ]
                if initial
                else [],
                questions=[
                    PlannedQuestion(
                        key=f"initial-{i}",
                        text=f"Independently evaluate evidence and alternatives for {o['text']}",
                        domains=["Technical validation"],
                        objective_keys=[o.get("provenance", {}).get("key", o["id"])],
                        reason="Decompose broad objective",
                        priority=70,
                        information_value=0.8,
                        completion_criteria="Independent original evidence for all objective acceptance criteria",
                    )
                    for i, o in enumerate(objectives[:2])
                ]
                if initial
                else [],
            )
        elif schema is DecisionAnalysis:
            result = DecisionAnalysis(
                proposals=[], rationale="No strategic decision proposed by this fixture"
            )
        elif schema is Synthesis:
            result = Synthesis(
                summary="Synthetic investigation complete",
                unresolved_blockers=[],
                evidence_ids=context.get("evidence_ids", []),
            )
        else:
            raise ValueError("Unsupported synthetic schema")
        return schema.model_validate(result.model_dump()), {
            "provider": "synthetic",
            "model": "fixture",
            "estimated_cost": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "fallback_events": [],
        }


class Verification(StrictModel):
    supported: bool
    rationale: str
    jurisdiction_matches: bool
    scope_matches: bool
    time_matches: bool
