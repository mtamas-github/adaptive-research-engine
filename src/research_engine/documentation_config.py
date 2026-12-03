"""Domain-independent document definitions and project override policies."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from research_engine.config_base import StrictModel

DocumentLevel = Literal["investigation", "domain", "strategic"]
DocumentTrigger = Literal[
    "task_completed", "wave_completed", "decision_milestone", "research_milestone", "manual"
]
SectionName = Literal[
    "objective_progress",
    "research_gaps",
    "investigation_strategy",
    "verified_facts",
    "inferences",
    "unsupported_claims",
    "assumptions",
    "recommendations",
    "contradictions",
    "approved_decisions",
    "decision_history",
    "risks",
    "opportunities",
    "open_questions",
    "investigation",
    "execution",
    "milestones",
]
ALL_SECTIONS: list[SectionName] = [
    "objective_progress",
    "research_gaps",
    "investigation_strategy",
    "verified_facts",
    "inferences",
    "unsupported_claims",
    "assumptions",
    "recommendations",
    "contradictions",
    "approved_decisions",
    "decision_history",
    "risks",
    "opportunities",
    "open_questions",
    "investigation",
    "execution",
]


class DocumentType(StrictModel):
    level: DocumentLevel
    title: str = Field(default="{{ scope.name }}", min_length=1, max_length=1000)
    template: str = Field(default="standard", pattern=r"^[a-z][a-z0-9_-]*$")
    sections: list[SectionName] = Field(default_factory=lambda: ALL_SECTIONS.copy())
    triggers: list[DocumentTrigger]
    domains: list[str] = Field(default_factory=list)
    enabled: bool = True

    @model_validator(mode="after")
    def strategic_gate(self) -> DocumentType:
        if self.level == "strategic" and set(self.triggers) & {"task_completed", "wave_completed"}:
            raise ValueError(
                "Strategic documents require milestone triggers; use strategic_wave_interval for wave checkpoints"
            )
        return self


def default_types() -> dict[str, DocumentType]:
    return {
        "investigation_report": DocumentType(
            level="investigation",
            title="Investigation: {{ scope.name }}",
            triggers=["task_completed", "wave_completed", "decision_milestone", "manual"],
        ),
        "domain_review": DocumentType(
            sections=[s for s in ALL_SECTIONS if s not in {"investigation", "execution"}],
            level="domain",
            title="Domain review: {{ scope.name }}",
            triggers=["wave_completed", "decision_milestone", "manual"],
        ),
        "strategic_review": DocumentType(
            sections=[s for s in ALL_SECTIONS if s not in {"investigation", "execution"}]
            + ["milestones"],
            level="strategic",
            title="{{ project.name }}: strategic review",
            triggers=["decision_milestone", "research_milestone", "manual"],
        ),
    }


MilestoneName = Literal[
    "decision_proposed",
    "decision_resolved",
    "run_completed",
    "manual",
    "strategy_revised",
    "plan_resolved",
]


def default_milestones() -> list[MilestoneName]:
    return [
        "decision_proposed",
        "decision_resolved",
        "run_completed",
        "manual",
        "strategy_revised",
        "plan_resolved",
    ]


class DocumentationConfig(StrictModel):
    enabled: bool = True
    document_types: dict[str, DocumentType] = Field(default_factory=default_types)
    templates: dict[str, str] = Field(default_factory=dict)
    default_domain: str = Field(default="General", min_length=1, max_length=250)
    strategic_milestones: list[MilestoneName] = Field(default_factory=default_milestones)
    strategic_wave_interval: int = Field(default=0, ge=0, le=100)
    max_render_attempts: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def definitions(self) -> DocumentationConfig:
        import re

        for name, definition in self.document_types.items():
            if len(name) > 100 or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
                raise ValueError("Invalid document type key")
            if definition.template != "standard" and definition.template not in self.templates:
                raise ValueError(f"Unknown document template: {definition.template}")
        if any(len(text) > 65536 for text in self.templates.values()):
            raise ValueError("Document templates must not exceed 64KiB")
        return self
