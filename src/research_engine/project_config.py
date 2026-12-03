"""Trusted, versionable project methodology, evidence requirements and approval gates."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from research_engine.acquisition_config import AcquisitionScope, SourcePermission
from research_engine.config_base import StrictModel

Classification = Literal[
    "reported_unverified",
    "preliminary",
    "inference",
    "hypothesis",
    "assumption",
    "estimate",
    "strategic_preference",
    "open_question",
]


class EvidenceRequirement(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=100)
    text: str = Field(min_length=1, max_length=4000)
    min_independent_sources: int = Field(default=2, ge=1, le=20)


class ObjectiveSeed(StrictModel):
    key: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=12000)
    acceptance_criteria: list[EvidenceRequirement] = Field(default_factory=list, max_length=30)


class DecisionSeed(ObjectiveSeed):
    alternatives: list[str] = Field(default_factory=list, max_length=30)
    evaluation_criteria: list[str] = Field(default_factory=list, max_length=30)
    required_evidence: list[EvidenceRequirement] = Field(default_factory=list, max_length=30)
    dependencies: list[str] = Field(default_factory=list, max_length=30)
    unresolved_questions: list[str] = Field(default_factory=list, max_length=30)
    requires_human_approval: bool = True


class DeliverableSeed(ObjectiveSeed):
    document_type: str = Field(min_length=1, max_length=100)
    mandatory: bool = True
    objective_keys: list[str] = Field(default_factory=list)
    decision_keys: list[str] = Field(default_factory=list)


class BackgroundDocument(StrictModel):
    path: str
    classification: Classification = "reported_unverified"
    origin: str = "project_import"
    description: str = ""


class Methodology(StrictModel):
    instructions: str = Field(default="", max_length=12000)
    scope: str = Field(default="", max_length=4000)
    source_preferences: list[str] = Field(default_factory=list, max_length=30)
    critical_constraints: list[str] = Field(default_factory=list, max_length=30)
    alternative_explanations: list[str] = Field(default_factory=list, max_length=30)
    required_search_languages: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Exact scope language IDs in which discovery searches are mandatory; acquired evidence-language coverage is assessed separately",
    )


class EvidencePolicy(StrictModel):
    imported_status: Literal["reported_unverified"] = "reported_unverified"
    require_original_sources: Literal[True] = True
    require_independent_validation: Literal[True] = True
    investigate_disconfirmation: bool = True
    min_independent_sources: int = Field(default=2, ge=1, le=20)


class PlanningPolicy(StrictModel):
    enabled: bool = True
    objectives_as_tasks: bool = False
    approve_initial_plan: bool = False
    wave_planning: bool = True
    operation_budget: float = Field(default=2, gt=0)
    context_chars: int = Field(default=30000, ge=8000, le=200000)
    max_plan_tasks: int = Field(default=20, ge=1, le=100)
    max_domains: int = Field(default=50, ge=1, le=200)
    strategic_synthesis_milestones: list[Literal["initial", "run_completed"]] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def explicit_bypass(self) -> PlanningPolicy:
        if not self.enabled and not self.objectives_as_tasks:
            raise ValueError(
                "Disabling initial planning requires explicit objectives_as_tasks: true"
            )
        return self


class HumanGates(StrictModel):
    objective_changes: Literal[True] = True
    approved_decision_changes: Literal[True] = True
    completion: bool = False


class ProjectResearchConfig(StrictModel):
    acquisition_scope: AcquisitionScope = Field(default_factory=AcquisitionScope)
    acquisition_permissions: list[SourcePermission] = Field(default_factory=list, max_length=200)
    methodology: Methodology = Field(default_factory=Methodology)
    evidence_policy: EvidencePolicy = Field(default_factory=EvidencePolicy)
    planning: PlanningPolicy = Field(default_factory=PlanningPolicy)
    research_depth: int | None = Field(default=None, ge=1, le=10)
    research_breadth: int | None = Field(default=None, ge=1, le=10)
    human_review_gates: HumanGates = Field(default_factory=HumanGates)
    agent_instructions: dict[str, str] = Field(default_factory=dict)
    required_deliverables: list[DeliverableSeed] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def instructions(self) -> ProjectResearchConfig:
        roles = {
            "director",
            "researcher",
            "extractor",
            "verifier",
            "verifier_secondary",
            "critic",
            "analyst",
            "synthesis",
            "acquisition_planner",
            "acquisition_extractor",
            "acquisition_coverage",
            "acquisition_writer",
        }
        if set(self.agent_instructions) - roles or any(
            len(v) > 12000 for v in self.agent_instructions.values()
        ):
            raise ValueError("Unknown agent role or instruction extension exceeds 12000 characters")
        keys = [d.key for d in self.required_deliverables]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate deliverable keys")
        return self
