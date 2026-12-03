"""Deterministic synthetic fixtures only; no real research, network or paid calls."""

from __future__ import annotations

from typing import Any

from research_engine.agents.schemas import (
    ClaimProposal,
    Critique,
    DecisionAnalysis,
    DomainProposal,
    Extraction,
    Plan,
    PlannedQuestion,
    StrategicPlan,
    Synthesis,
    TaskProposal,
    Verification,
)
from research_engine.providers.base import T
from research_engine.workers.base import ResearchRequest, RetrievedSource, WorkerResult


class SyntheticWorker:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def research(self, request: ResearchRequest) -> WorkerResult:
        self.calls.append(request.task_id)
        content = (
            "The synthetic component supports mode A. Mode B has not been tested."
            if request.depth == 0
            else "The synthetic follow-up confirms mode B requires a separate test."
        )
        return WorkerResult(
            report=content,
            context=[content],
            sources=[
                RetrievedSource(
                    url=f"https://example.com/fixture/{request.depth}",
                    title="Synthetic fixture",
                    content=content,
                    retrieval_status="retrieved",
                    preservation_permitted=True,
                )
            ],
            reported_cost=0,
            provider="synthetic",
        )


class SyntheticAgents:
    def __init__(self, *, review: bool = False, contradiction: bool = False) -> None:
        self.review = review
        self.contradiction = contradiction
        self.calls: list[str] = []

    async def generate(
        self, role: str, context: dict[str, Any], schema: type[T]
    ) -> tuple[T, dict[str, Any]]:
        self.calls.append(role)
        depth = int(context.get("depth", 0))
        if schema is Extraction:
            result: Any = Extraction(
                claims=[
                    ClaimProposal.model_validate(
                        {
                            "text": context["report"].split(". ")[0],
                            "kind": "direct",
                            "jurisdiction": None,
                            "time_period": None,
                            "units": None,
                            "evidence": [
                                {
                                    "source_url": context["sources"][0]["url"],
                                    "excerpt": context["sources"][0]["text"],
                                    "locator": "paragraph 1",
                                    "stance": "supporting",
                                }
                            ],
                        }
                    )
                ],
                assumptions=[],
                risks=[],
                opportunities=[],
                unresolved_questions=["Is mode B supported?"] if depth == 0 else [],
            )
        elif schema is Verification:
            relevant = context["excerpt"] in context["original"]
            result = Verification(
                supported=relevant,
                rationale="Synthetic passage supports the claim" if relevant else "Missing passage",
                jurisdiction_matches=True,
                scope_matches=True,
                time_matches=True,
            )
        elif schema is Critique:
            followup = {
                "text": "Verify the synthetic component's mode B using a separate test",
                "reason": "Missing evidence for mode B",
                "priority": 75,
                "information_value": 0.8,
                "completion_criteria": "Original test result or explicit blocker",
                "depends_on": [],
            }
            result = Critique(
                contradictions=["Synthetic test scope conflicts"]
                if self.contradiction and depth == 0
                else [],
                followups=[TaskProposal.model_validate(followup)] if depth == 0 else [],
                critical_blocker=False,
                needs_human=self.review and depth == 0,
                rationale="Synthetic independent critical review",
            )
        elif schema is StrategicPlan:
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
        elif schema is Plan:
            result = Plan(
                tasks=[], objectives_addressed=depth > 0, rationale="Synthetic coverage evaluation"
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
