"""HTTP contracts. The frontend's TypeScript types are generated from these
(OpenAPI); nested records whose shape the pipeline owns stay ``dict``."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from research_engine.workspace.plans import Issue, PlanContent, PlanLimits, Workspace


class Out(BaseModel):
    model_config = ConfigDict(extra="ignore", json_schema_serialization_defaults_required=True)


# --------------------------------------------------------------------------- requests


class Authority(BaseModel):
    """A person's explicit spending authority for one submission."""

    allow_paid: bool = False
    approved_models: list[str] = Field(default_factory=list)
    max_usd: Decimal | None = None


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=250)
    workspace: Workspace = Field(default_factory=Workspace)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=250)
    status: Literal["active", "archived"] | None = None
    workspace: Workspace | None = None


class PlanCreate(BaseModel):
    based_on: str | None = None
    content: PlanContent | None = None


class PlanSave(BaseModel):
    content: PlanContent
    version: int | None = None


class PlanGenerate(BaseModel):
    authority: Authority
    selected: list[str] = Field(default_factory=list)
    instructions: str = Field(default="", max_length=2000)
    profile: str | None = None
    idempotency_key: str = Field(min_length=8, max_length=120)


class Submit(BaseModel):
    authority: Authority
    idempotency_key: str = Field(min_length=8, max_length=120)


class ContinueInvestigation(Submit):
    limits: PlanLimits | None = None


class InvestigationTitle(BaseModel):
    title: str | None = Field(default=None, max_length=120)


class InvestigationAction(BaseModel):
    usd: Decimal | None = None
    reason: str | None = None


class AcceptPrerequisite(BaseModel):
    note: str = Field(default="", max_length=2000)


class AssessmentNote(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    rationale: str = Field(default="", max_length=8000)
    assumptions: list[str] = Field(default_factory=list, max_length=20)


# --------------------------------------------------------------------------- responses


class Spend(Out):
    total: str
    reported: str
    estimated: str


class JobOut(Out):
    id: str
    project_id: str
    project: str | None = None
    kind: str
    status: str
    run_id: str | None
    plan_id: str | None
    item_key: str | None
    sequence_id: str | None
    cancel_requested: bool
    created_at: str | None
    started_at: str | None
    ended_at: str | None
    lease_expires_at: str | None
    error: str | None
    result: dict[str, Any]
    authority: dict[str, Any]
    question: str | None


class ProjectSummary(Out):
    id: str
    name: str
    objective: str
    status: str
    created_at: str | None
    last_activity: str | None
    investigations: int
    coverage: dict[str, int]
    pending_reviews: int
    active_runs: int
    active_jobs: int
    recorded_usd: str


class RunBrief(Out):
    id: str
    status: str
    state: str
    stop_reason: str | None
    coverage: str | None
    report: str | None
    started_at: str | None
    ended_at: str | None


class InvestigationSummary(Out):
    id: str
    title: str | None
    title_source: Literal["set", "plan", "derived"] | None
    question: str
    role: str | None
    parent_id: str | None
    lifecycle: str
    blocked_reason: str | None
    coverage: str
    ready_to_close: bool
    criteria: int
    jurisdiction: str | None
    languages: list[str]
    attempts: int
    executions: int
    adopted_executions: int
    spend_usd: str
    open_authorisations: list[Any]
    latest_run: RunBrief | None
    created_at: str | None


class RunSummary(Out):
    id: str
    project_id: str
    project: str
    kind: str
    investigation_id: str | None
    investigation: str | None
    investigation_title: str | None
    question: str | None
    status: str
    state: str
    owner_live: bool
    mode: str
    stop_reason: str | None
    round: int
    active_seconds: float | None
    started_at: str | None
    ended_at: str | None
    last_activity: str | None
    dispatches: dict[str, int]
    spend: Spend
    limits: dict[str, Any] | None
    coverage: str | None
    programme_run: str | None
    job: JobOut | None


class Criterion(Out):
    id: str
    key: str
    title: str | None
    text: str
    status: str
    answer: str | None
    gaps: list[str]
    stale: bool
    exhausted: bool
    search_value: str | None
    evidence_ids: list[str]
    assessed_in_run: str | None
    assessed_at: str | None


class Gap(Out):
    id: str
    criterion_id: str | None
    text: str
    attempts: int | None
    evidence: int | None
    worked: bool | None
    disposition: str | None
    reason: str | None
    status: str
    queued_searches: list[str]
    queued_links: list[str]


class GapWithInvestigation(Gap):
    investigation_id: str
    investigation: str


class Gaps(Out):
    run_id: str | None
    gaps: list[Gap]
    queued_searches: int
    log: list[dict[str, Any]]


class SourceRef(Out):
    id: str
    title: str
    url: str
    publisher: str | None


class Finding(Out):
    evidence_id: str
    claim_id: str
    text: str
    kind: str
    time_period: str | None
    units: str | None
    jurisdiction: str | None
    verification: str
    stance: str
    excerpt: str
    source: SourceRef


class Findings(Out):
    total: int
    counts: dict[str, int]
    items: list[Finding]


class Execution(RunBrief):
    adopted: bool
    mode: str
    fingerprint: str
    rounds: int
    active_seconds: float | None
    spend: Spend
    review_reason: str | None
    files: dict[str, str]
    programme_run: str | None


class ChildInvestigation(Out):
    id: str
    title: str | None
    question: str
    lifecycle: str
    coverage: str
    blocked_reason: str | None


class InvestigationDetail(Out):
    id: str
    project_id: str
    title: str | None
    title_source: Literal["set", "plan", "derived"] | None
    question: str
    role: str | None
    lifecycle: str
    blocked_reason: str | None
    coverage: str
    ready_to_close: bool
    scope: dict[str, Any]
    attempts: int
    authorisations: list[dict[str, Any]]
    proposal: dict[str, Any] | None
    parent_id: str | None
    children: list[ChildInvestigation]
    criteria: list[Criterion]
    gaps: Gaps
    findings: list[Finding]
    executions: list[Execution]
    programme_summary: str | None
    continuable: bool = False


class EvidenceDetail(Finding):
    locator: str
    extraction_method: str
    verdict: dict[str, Any] | None
    found_in_run: str | None
    claim: dict[str, Any]
    passage: dict[str, Any] | None
    document: dict[str, Any] | None
    source_detail: dict[str, Any]
    other_evidence: list[dict[str, Any]]


class SourceOut(Out):
    id: str
    title: str
    url: str
    canonical_url: str
    publisher: str | None
    published_at: str | None
    retrieved_at: str | None
    retrieval_status: str
    license_constraints: str | None
    versions: int
    verified_evidence: int
    aliases: list[Any]


class Sources(Out):
    total: int
    items: list[SourceOut]


class Conflicts(Out):
    contradictions: list[dict[str, Any]]
    assumptions: list[dict[str, Any]]
    rejected_evidence: int


class Dispatch(Out):
    id: str
    agent: str
    status: str
    provider: str | None
    model: str | None
    operation_key: str
    created_at: str | None
    updated_at: str | None
    duration_seconds: float | None
    retry_count: int
    error: str | None
    bound_usd: str | None
    usable: bool | None
    rejected: list[str]
    late_receipt: str | None
    meta: dict[str, Any]
    has_response: bool
    cost: str | None
    cost_kind: str | None
    input_tokens: int | None
    output_tokens: int | None


class Event(Out):
    event: str
    at: str | None
    actor: str
    details: dict[str, Any]


class RunDetail(RunSummary):
    fingerprint: str
    criteria_keys: dict[str, str]
    outcome: dict[str, Any] | None
    research: dict[str, Any] | None
    plan: Gaps | None
    current_child: dict[str, Any] | None
    children_done: list[dict[str, Any]]
    children: list[RunSummary]
    parent_run: str | None
    files: dict[str, str]
    dispatches_detail: list[Dispatch] = Field(default_factory=list)
    searches: list[Event]
    events: list[Event]
    jobs: list[JobOut]
    owner: str | None
    owner_expires_at: str | None


class DocumentOut(Out):
    id: str
    type: str
    title: str
    run_id: str | None
    investigation_id: str | None = None
    investigation_title: str | None = None
    execution: int | None = None
    adopted: bool = False
    run_kind: str | None = None
    date: str | None = None
    report_state: str | None
    available: bool = True
    note: str | None = None


class DocumentText(DocumentOut):
    markdown: str


class InvestigationSpend(Out):
    id: str
    title: str | None
    question: str
    role: str | None
    runs: int
    own_usd: str
    children_usd: str
    programme_total_usd: str | None


class RunSpend(Spend):
    id: str
    kind: str
    status: str
    started_at: str | None
    question: str | None


class Resources(Out):
    total_usd: str
    reported_usd: str
    estimated_usd: str
    interrupted_charges_usd: str
    usage_rows: int
    by: dict[str, dict[str, str]]
    runs: list[RunSpend]
    investigations: list[InvestigationSpend]
    budget_summary: dict[str, Any]


class NextItem(Out):
    key: str
    title: str
    question: str
    max_usd: str
    status: str
    eligible: bool
    reasons: list[str]
    coverage: str
    job: dict[str, Any] | None


class ProjectInfo(Out):
    id: str
    name: str
    description: str
    status: str
    created_at: str | None


class PlanRef(Out):
    id: str
    revision: int
    approved_at: str | None


class InvestigationRef(Out):
    investigation_id: str
    investigation_title: str | None
    investigation_question: str


class CriterionRef(InvestigationRef):
    criterion_id: str
    title: str | None
    text: str
    status: str
    assessed_at: str | None


class EstablishedCriterion(CriterionRef):
    answer: str
    evidence: int


class UnansweredCriterion(CriterionRef):
    gaps: list[str]


class Continuation(InvestigationRef):
    reason: str | None
    at: str | None
    times: int


class Notice(Out):
    code: str
    message: str


class Permissions(Out):
    use_acquisition_permissions: bool
    installation_rules: int
    project_file: str | None
    project_file_rules: int | None
    project_file_error: str | None
    recorded_brief: str | None
    recorded_brief_file: str | None
    recorded_brief_rules: int | None


class ActivityDay(Out):
    date: str
    documents: int
    claims: int
    verified: int


class ProjectMetrics(Out):
    dispatches: dict[str, int]
    completed_searches: int
    verification: dict[str, int]
    contradictions: dict[str, int]
    activity: list[ActivityDay]


class Overview(Out):
    project: ProjectInfo
    workspace: Workspace
    investigations: list[InvestigationSummary]
    criteria: dict[str, int]
    established: list[EstablishedCriterion]
    unanswered: list[UnansweredCriterion]
    continuations: list[Continuation]
    ready_to_close: list[InvestigationRef]
    plan: PlanRef | None
    draft_plans: int
    next: list[NextItem]
    open_gaps: list[GapWithInvestigation]
    open_gap_count: int
    gap_status: dict[str, int]
    report_count: int
    active_runs: list[RunSummary]
    active_jobs: list[JobOut]
    recent_runs: list[RunSummary]
    documents: list[DocumentOut]
    recorded_usd: str
    notices: list[Notice]


class ReviewItem(Out):
    type: str
    project_id: str
    project: str | None
    investigation_id: str | None = None
    run_id: str | None = None
    job_id: str | None = None
    title: str
    reason: str | None
    context: dict[str, Any]
    actions: list[str]


class Reviews(Out):
    items: list[ReviewItem]
    historical: list[dict[str, Any]]


class ItemState(Out):
    key: str
    status: str
    investigation_id: str | None
    lifecycle: str | None
    coverage: str
    latest_run: dict[str, Any] | None
    job: dict[str, Any] | None
    accepted: bool
    met: bool
    unmet_prerequisites: list[str]
    eligible: bool
    reasons: list[str]


class PlanSummary(Out):
    id: str
    project_id: str
    revision: int
    status: str
    based_on: str | None
    created_at: str | None
    updated_at: str | None
    approved_at: str | None
    approved_by: str | None
    investigations: int
    version: int


class PlanDetail(PlanSummary):
    content: PlanContent
    issues: list[Issue]
    states: list[ItemState]
    drafts: list[dict[str, Any]]
    jobs: list[JobOut]


class ConsolidatedInvestigation(Out):
    id: str
    title: str | None
    question: str
    role: str | None
    lifecycle: str
    coverage: str
    criteria: list[Criterion]


class Consolidation(Out):
    objective: str
    investigations: list[ConsolidatedInvestigation]
    unique_evidence_cited: int
    unique_verified_claims_cited: int
    assessments: list[dict[str, Any]]
    synthesis_available: bool
    synthesis_note: str


class ModelProfileOut(Out):
    name: str
    provider: str
    model: str
    requires_approval: bool
    max_context_chars: int
    max_output_tokens: int
    roles: list[str]


class Configuration(Out):
    project: ProjectInfo
    workspace: Workspace
    other_settings: list[str]
    models: list[ModelProfileOut]
    default_models: dict[str, str]
    execution_profile: str | None
    acquisition_permissions: int
    permissions: Permissions


class System(Out):
    database: str
    revision: str | None
    expected_revision: str | None
    artifact_dir: str | None
    storage_dir: str
    config_dir: str
    worker: dict[str, Any]
    counts: dict[str, int]
    models: list[ModelProfileOut]
    auth_required: bool


class Message(Out):
    message: str
