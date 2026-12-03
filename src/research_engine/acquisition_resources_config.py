"""Configurable research-stage ceilings; no runtime imports or project structures."""

from __future__ import annotations

from decimal import Decimal

from pydantic import Field, model_validator

from research_engine.config_base import StrictModel


class StageLimit(StrictModel):
    max_model_calls: int = Field(default=0, ge=0, le=10000)
    max_search_calls: int = Field(default=0, ge=0, le=10000)
    max_cost_usd: Decimal = Field(ge=0, allow_inf_nan=False)


def default_stages() -> dict[str, StageLimit]:
    return {
        "coverage": StageLimit(max_model_calls=8, max_cost_usd=Decimal("0.20")),
        "acquisition": StageLimit(max_search_calls=4, max_cost_usd=Decimal("0.064")),
        "extraction": StageLimit(max_model_calls=6, max_cost_usd=Decimal("0.08")),
        "verification": StageLimit(max_model_calls=8, max_cost_usd=Decimal("0.20")),
        "report": StageLimit(max_model_calls=1, max_cost_usd=Decimal("0.40")),
        "criticism": StageLimit(max_model_calls=2, max_cost_usd=Decimal("0.03")),
    }


class ResearchStagePolicy(StrictModel):
    enabled: bool = False
    baseline_id: str = Field(default="question-driven-v1", min_length=1, max_length=128)
    stages: dict[str, StageLimit] = Field(default_factory=default_stages)
    protected_stages: list[str] = Field(default_factory=lambda: ["coverage", "report"])

    @model_validator(mode="after")
    def valid_stages(self) -> ResearchStagePolicy:
        if len(set(self.protected_stages)) != len(self.protected_stages):
            raise ValueError("Protected research stages must be unique")
        if any(name not in self.stages for name in self.protected_stages):
            raise ValueError("Every protected research stage needs a resource limit")
        if not self.stages or any(not name or ":" in name for name in self.stages):
            raise ValueError("Research stages need nonempty names without colons")
        # PostgreSQL JSONB canonicalizes object-key order. Keep the frozen
        # fingerprint stable before and after the first persisted round trip.
        self.stages = dict(sorted(self.stages.items()))
        return self
