from typing import Literal

from pydantic import Field

from research_engine.config import StrictModel


class EvidenceProposal(StrictModel):
    source_url: str
    excerpt: str = Field(min_length=1, max_length=12000)
    locator: str = Field(min_length=1)
    stance: Literal["supporting", "opposing"]


class ClaimProposal(StrictModel):
    text: str = Field(min_length=1, max_length=12000)
    kind: Literal[
        "direct",
        "inference",
        "assertion",
        "reported_unverified",
        "preliminary",
        "hypothesis",
        "assumption",
        "estimate",
        "strategic_preference",
    ]
    jurisdiction: str | None
    time_period: str | None
    units: str | None
    evidence: list[EvidenceProposal]


class Extraction(StrictModel):
    claims: list[ClaimProposal] = Field(max_length=30)
    assumptions: list[str] = Field(max_length=20)
    risks: list[str] = Field(max_length=20)
    opportunities: list[str] = Field(max_length=20)
    unresolved_questions: list[str] = Field(max_length=20)


class Verification(StrictModel):
    supported: bool = Field(
        description="Original passage substantiates the proposed evidence stance relative to the claim"
    )
    rationale: str
    jurisdiction_matches: bool
    scope_matches: bool
    time_matches: bool


class TaskProposal(StrictModel):
    text: str = Field(min_length=3, max_length=2000)
    reason: str
    priority: int = Field(ge=0, le=100)
    information_value: float = Field(ge=0, le=1)
    completion_criteria: str
    # Existing project task UUIDs, validated by the deterministic scheduler.
    depends_on: list[str] = Field(default_factory=list, max_length=20)


class Plan(StrictModel):
    tasks: list[TaskProposal] = Field(max_length=20)
    objectives_addressed: bool
    rationale: str


class ResearchGap(StrictModel):
    kind: Literal[
        "unsupported_claim", "missing_evidence", "retrieval_failure", "incomplete_coverage"
    ]
    text: str
    retry_original: bool = True


class Critique(StrictModel):
    gaps: list[ResearchGap] = Field(default_factory=list, max_length=30)
    contradictions: list[str] = Field(max_length=20)
    followups: list[TaskProposal] = Field(max_length=20)
    critical_blocker: bool
    needs_human: bool
    rationale: str


class DecisionProposal(StrictModel):
    logical_key: str
    text: str
    recommendation: str
    alternatives: list[str]
    criteria: list[str]
    evidence_ids: list[str]
    opposing_evidence_ids: list[str]
    affected_milestones: list[str]
    roadmap_diff: str


class DecisionAnalysis(StrictModel):
    proposals: list[DecisionProposal] = Field(max_length=10)
    rationale: str


class Synthesis(StrictModel):
    summary: str
    unresolved_blockers: list[str]
    evidence_ids: list[str]


class PlannedQuestion(TaskProposal):
    key: str = Field(min_length=1, max_length=100)
    domains: list[str] = Field(default_factory=list, max_length=10)
    objective_keys: list[str] = Field(default_factory=list, max_length=20)
    decision_keys: list[str] = Field(default_factory=list, max_length=20)
    evidence_requirements: list[str] = Field(default_factory=list, max_length=20)
    expected_contribution: str = ""


class DomainProposal(StrictModel):
    name: str = Field(min_length=1, max_length=250)
    rationale: str = Field(min_length=1, max_length=4000)


class TaskChange(StrictModel):
    task_id: str
    action: Literal[
        "reprioritise",
        "defer",
        "cancel",
        "dependencies",
        "reopen",
        "retry",
        "duplicate",
        "assign_domains",
    ]
    rationale: str = Field(min_length=1, max_length=4000)
    priority: int = Field(default=50, ge=0, le=100)
    depends_on: list[str] = Field(default_factory=list, max_length=20)
    duplicate_of: str | None = None
    domains: list[str] = Field(default_factory=list, max_length=10)


class CriterionAssessment(StrictModel):
    key: str
    satisfied: bool
    rationale: str = Field(min_length=1, max_length=4000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=50)
    opposing_evidence_ids: list[str] = Field(default_factory=list, max_length=50)


class CompletionProposal(StrictModel):
    target_type: Literal["task", "question", "objective", "decision", "deliverable"]
    target_id: str
    state: Literal[
        "uninvestigated",
        "partially_investigated",
        "evidence_insufficient",
        "contradictory_evidence",
        "addressed",
        "requires_human_investigation",
        "blocked",
    ]
    rationale: str = Field(min_length=1, max_length=4000)
    criteria: list[CriterionAssessment] = Field(default_factory=list, max_length=30)
    disconfirmation_searched: bool = False
    resolved_questions: list[str] = Field(default_factory=list, max_length=30)


class StrategicPlan(StrictModel):
    strategy: str = Field(min_length=1, max_length=12000)
    rationale: str = Field(min_length=1, max_length=8000)
    domains: list[DomainProposal] = Field(default_factory=list, max_length=30)
    questions: list[PlannedQuestion] = Field(default_factory=list, max_length=100)
    task_changes: list[TaskChange] = Field(default_factory=list, max_length=100)
    new_objectives: list["ObjectiveSeed"] = Field(default_factory=list, max_length=20)
    assessments: list[CompletionProposal] = Field(default_factory=list, max_length=100)
    challenged_claim_ids: list[str] = Field(default_factory=list, max_length=30)
    decision_changes: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Approved decision IDs requiring human reconsideration; never amend approved decisions automatically",
    )
    alternatives_considered: list[str] = Field(default_factory=list, max_length=20)


from research_engine.project_config import ObjectiveSeed  # noqa: E402

StrategicPlan.model_rebuild()
