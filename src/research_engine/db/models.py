"""Application records live in the research schema.

Tables of the retired strategic controller stay mapped: their history is exported and
documented, and nothing drops them."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        schema="research",
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        },
    )


class Record:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    version: Mapped[int] = mapped_column(default=1)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class ProjectRecord(Record):
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("research.projects.id"), index=True)

    @declared_attr.directive
    def __table_args__(cls) -> tuple[Any, ...]:
        return (UniqueConstraint("project_id", "id"),)


class ResearchProject(Record, Base):
    __tablename__ = "projects"
    name: Mapped[str] = mapped_column(String(250), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(default="active")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class ResearchObjective(ProjectRecord, Base):
    __tablename__ = "objectives"
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(default="unresolved")
    acceptance_criteria: Mapped[str] = mapped_column(Text, default="")


class ResearchDomain(ProjectRecord, Base):
    __tablename__ = "domains"
    name: Mapped[str] = mapped_column(String(250))
    status: Mapped[str] = mapped_column(default="unassessed")
    __table_args__ = (UniqueConstraint("project_id", "id"), UniqueConstraint("project_id", "name"))


class ResearchQuestion(ProjectRecord, Base):
    __tablename__ = "questions"
    text: Mapped[str] = mapped_column(Text)
    canonical_key: Mapped[str] = mapped_column(String(64))
    jurisdiction: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(default="unresolved")
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "canonical_key"),
    )


class ResearchTask(ProjectRecord, Base):
    __tablename__ = "tasks"
    question_id: Mapped[uuid.UUID | None]
    objective_id: Mapped[uuid.UUID | None]
    decision_id: Mapped[uuid.UUID | None]
    parent_id: Mapped[uuid.UUID | None]
    text: Mapped[str] = mapped_column(Text)
    canonical_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(default="pending", index=True)
    priority: Mapped[int] = mapped_column(default=50)
    information_value: Mapped[float] = mapped_column(default=1)
    estimated_cost: Mapped[Decimal] = mapped_column(Numeric(16, 6), default=1)
    depth: Mapped[int] = mapped_column(default=0)
    attempt_count: Mapped[int] = mapped_column(default=0)
    reason: Mapped[str] = mapped_column(Text, default="human request")
    completion_criteria: Mapped[str] = mapped_column(
        Text, default="Source-backed answer or explicit blocker"
    )
    error: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "canonical_key"),
        ForeignKeyConstraint(
            ["project_id", "parent_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "question_id"],
            ["research.questions.project_id", "research.questions.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "objective_id"],
            ["research.objectives.project_id", "research.objectives.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "decision_id"],
            ["research.decisions.project_id", "research.decisions.id"],
        ),
        CheckConstraint(
            "estimated_cost > 0 AND depth >= 0 AND attempt_count >= 0", name="task_limits"
        ),
        CheckConstraint(
            "status IN ('pending','running','completed','failed','blocked','cancelled','deferred')",
            name="task_status",
        ),
    )


class ResearchTaskDependency(ProjectRecord, Base):
    __tablename__ = "task_dependencies"
    task_id: Mapped[uuid.UUID]
    prerequisite_id: Mapped[uuid.UUID]
    relation: Mapped[str] = mapped_column(default="prerequisite")
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "task_id", "prerequisite_id"),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "prerequisite_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        CheckConstraint("task_id <> prerequisite_id", name="not_self"),
    )


class ResearchRun(ProjectRecord, Base):
    __tablename__ = "runs"
    status: Mapped[str] = mapped_column(default="created")
    mode: Mapped[str] = mapped_column(default="live")
    stop_reason: Mapped[str | None] = mapped_column(Text)
    config_hash: Mapped[str] = mapped_column(String(64))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_seconds: Mapped[float | None] = mapped_column(Float)
    active_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    wave: Mapped[int] = mapped_column(default=0)
    # Execution ownership (``pipeline.repository``): the driver executing the run, and
    # its lease. A programme run and its open child run share one owner.
    owner: Mapped[str | None] = mapped_column(String(200))
    owner_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        CheckConstraint(
            "status IN ('created','running','paused','review','waiting','completed','cancelled',"
            "'failed')",
            name="run_status",
        ),
        CheckConstraint(
            "(active_seconds IS NULL OR (active_seconds >= 0 AND active_seconds < 'Infinity'::float8)) AND (active_started_at IS NULL OR active_seconds IS NOT NULL)",
            name="active_time_valid",
        ),
        Index(
            "uq_active_project_run",
            "project_id",
            unique=True,
            postgresql_where=(text("status IN ('created','running','paused','review')")),
        ),
    )


class AgentExecution(ProjectRecord, Base):
    __tablename__ = "agent_executions"
    run_id: Mapped[uuid.UUID]
    task_id: Mapped[uuid.UUID | None]
    agent: Mapped[str]
    operation_key: Mapped[str] = mapped_column(String(250))
    status: Mapped[str] = mapped_column(default="started")
    provider: Mapped[str | None]
    model: Mapped[str | None]
    prompt_hash: Mapped[str | None]
    duration_seconds: Mapped[float | None]
    retry_count: Mapped[int] = mapped_column(default=0)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("run_id", "operation_key"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
    )


class Source(ProjectRecord, Base):
    __tablename__ = "sources"
    original_url: Mapped[str] = mapped_column(Text)
    canonical_url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, default="")
    publisher: Mapped[str | None]
    published_at: Mapped[str | None]
    effective_at: Mapped[str | None]
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    jurisdiction: Mapped[str | None]
    category: Mapped[str] = mapped_column(default="web")
    content_hash: Mapped[str | None] = mapped_column(String(64))
    document_location: Mapped[str | None] = mapped_column(Text)
    retrieval_status: Mapped[str] = mapped_column(default="pending")
    verification_status: Mapped[str] = mapped_column(default="unverified")
    license_constraints: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "canonical_url"),
    )


class SourceDocument(ProjectRecord, Base):
    __tablename__ = "source_documents"
    source_id: Mapped[uuid.UUID]
    content_hash: Mapped[str] = mapped_column(String(64))
    location: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(default="text/plain")
    byte_size: Mapped[int]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("source_id", "content_hash"),
        ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
    )


class AcquisitionDocument(ProjectRecord, Base):
    """Immutable version descriptor, including versions whose full bytes cannot be retained."""

    __tablename__ = "acquisition_documents"
    source_id: Mapped[uuid.UUID]
    original_document_id: Mapped[uuid.UUID | None]
    raw_content_hash: Mapped[str] = mapped_column(String(64))
    text_hash: Mapped[str] = mapped_column(String(64))
    policy_hash: Mapped[str] = mapped_column(String(64))
    byte_size: Mapped[int]
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("source_id", "raw_content_hash", "policy_hash"),
        ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "original_document_id"],
            ["research.source_documents.project_id", "research.source_documents.id"],
        ),
    )


class SourcePassage(ProjectRecord, Base):
    __tablename__ = "source_passages"
    source_id: Mapped[uuid.UUID]
    acquisition_document_id: Mapped[uuid.UUID]
    content_hash: Mapped[str] = mapped_column(String(64))
    text: Mapped[str | None] = mapped_column(Text)
    locator: Mapped[str] = mapped_column(Text)
    start_offset: Mapped[int]
    end_offset: Mapped[int]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "id", "source_id"),
        UniqueConstraint("acquisition_document_id", "start_offset", "end_offset"),
        ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "acquisition_document_id"],
            ["research.acquisition_documents.project_id", "research.acquisition_documents.id"],
        ),
        CheckConstraint("start_offset >= 0 AND end_offset > start_offset", name="passage_offsets"),
    )


class DocumentLink(ProjectRecord, Base):
    """A hyperlink found in one document version. Immutable discovery record: the
    anchor text, heading and context all lie inside passages the source permission
    retained. Whether and when the link is followed is ``LinkState``."""

    __tablename__ = "document_links"
    source_id: Mapped[uuid.UUID]
    acquisition_document_id: Mapped[uuid.UUID]
    passage_id: Mapped[uuid.UUID]
    ordinal: Mapped[int]
    href: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    anchor_text: Mapped[str] = mapped_column(Text, default="")
    heading: Mapped[str | None] = mapped_column(Text)
    context: Mapped[str] = mapped_column(Text, default="")
    start_offset: Mapped[int]
    end_offset: Mapped[int]
    navigation: Mapped[bool] = mapped_column(default=False)
    depth: Mapped[int] = mapped_column(default=1)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("acquisition_document_id", "ordinal"),
        ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "acquisition_document_id"],
            ["research.acquisition_documents.project_id", "research.acquisition_documents.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "passage_id"],
            ["research.source_passages.project_id", "research.source_passages.id"],
        ),
        CheckConstraint("start_offset >= 0 AND end_offset >= start_offset", name="link_offsets"),
    )


class LinkState(ProjectRecord, Base):
    """Mutable execution state of one linked URL under one frozen source policy:
    offered to the assessor, selected, fetched, failed (with attempts) or denied."""

    __tablename__ = "link_states"
    policy_hash: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
    offers: Mapped[int] = mapped_column(default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    criterion_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    last_error: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "policy_hash", "url"),
        CheckConstraint(
            "status IN ('offered', 'selected', 'fetched', 'failed', 'denied')",
            name="link_status",
        ),
    )


class Claim(ProjectRecord, Base):
    __tablename__ = "claims"
    task_id: Mapped[uuid.UUID]
    text: Mapped[str] = mapped_column(Text)
    jurisdiction: Mapped[str | None]
    time_period: Mapped[str | None]
    units: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="unsupported")
    kind: Mapped[str] = mapped_column(default="assertion")
    confidence_rationale: Mapped[str] = mapped_column(Text, default="")
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
    )


class Evidence(ProjectRecord, Base):
    __tablename__ = "evidence"
    source_id: Mapped[uuid.UUID]
    document_id: Mapped[uuid.UUID | None]
    passage_id: Mapped[uuid.UUID | None]
    claim_id: Mapped[uuid.UUID]
    locator: Mapped[str] = mapped_column(Text)
    excerpt: Mapped[str] = mapped_column(Text)
    stance: Mapped[str] = mapped_column(default="supporting")
    verification_status: Mapped[str] = mapped_column(default="unverified")
    extraction_method: Mapped[str] = mapped_column(default="structured_agent")
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        ForeignKeyConstraint(
            ["project_id", "passage_id", "source_id"],
            [
                "research.source_passages.project_id",
                "research.source_passages.id",
                "research.source_passages.source_id",
            ],
        ),
        ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "document_id"],
            ["research.source_documents.project_id", "research.source_documents.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "claim_id"], ["research.claims.project_id", "research.claims.id"]
        ),
        CheckConstraint("stance IN ('supporting','opposing')", name="stance"),
    )


class KnowledgeRecord(ProjectRecord):
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(default="proposed")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class Finding(KnowledgeRecord, Base):
    __tablename__ = "findings"
    task_id: Mapped[uuid.UUID]
    claim_id: Mapped[uuid.UUID]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("task_id", "claim_id"),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "claim_id"], ["research.claims.project_id", "research.claims.id"]
        ),
    )


class Assumption(KnowledgeRecord, Base):
    __tablename__ = "assumptions"


class Contradiction(KnowledgeRecord, Base):
    __tablename__ = "contradictions"


class Risk(KnowledgeRecord, Base):
    __tablename__ = "risks"


class Opportunity(KnowledgeRecord, Base):
    __tablename__ = "opportunities"


class Decision(KnowledgeRecord, Base):
    __tablename__ = "decisions"
    logical_key: Mapped[str] = mapped_column(String(100))
    recommendation: Mapped[str] = mapped_column(Text, default="")
    alternatives: Mapped[list[str]] = mapped_column(JSONB, default=list)
    criteria: Mapped[list[str]] = mapped_column(JSONB, default=list)
    affected_milestones: Mapped[list[str]] = mapped_column(JSONB, default=list)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "logical_key", "version"),
        CheckConstraint(
            "status IN ('proposed','approved','rejected','superseded')", name="decision_status"
        ),
    )


class DecisionEvidence(ProjectRecord, Base):
    __tablename__ = "decision_evidence"
    decision_id: Mapped[uuid.UUID]
    evidence_id: Mapped[uuid.UUID]
    stance: Mapped[str]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("decision_id", "evidence_id", "stance"),
        ForeignKeyConstraint(
            ["project_id", "decision_id"],
            ["research.decisions.project_id", "research.decisions.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "evidence_id"], ["research.evidence.project_id", "research.evidence.id"]
        ),
        CheckConstraint("stance IN ('supporting','opposing')", name="decision_stance"),
    )


class HumanReview(ProjectRecord, Base):
    __tablename__ = "human_reviews"
    run_id: Mapped[uuid.UUID]
    review_key: Mapped[str] = mapped_column(String(250))
    status: Mapped[str] = mapped_column(default="pending")
    reason: Mapped[str] = mapped_column(Text)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("run_id", "review_key"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        CheckConstraint(
            "status IN ('pending','approved','rejected','modified','investigate')",
            name="review_status",
        ),
    )


class ResearchBudget(ProjectRecord, Base):
    __tablename__ = "budgets"
    scope: Mapped[str] = mapped_column(default="project")
    scope_id: Mapped[uuid.UUID]
    limit: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    spent: Mapped[Decimal] = mapped_column(Numeric(16, 6), default=0)
    reserved: Mapped[Decimal] = mapped_column(Numeric(16, 6), default=0)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "scope", "scope_id"),
        CheckConstraint('"limit" > 0 AND spent >= 0 AND reserved >= 0', name="budget_positive"),
        CheckConstraint("scope IN ('project','run','task')", name="budget_scope"),
    )


class UsageRecord(ProjectRecord, Base):
    __tablename__ = "usage"
    run_id: Mapped[uuid.UUID]
    task_id: Mapped[uuid.UUID | None]
    operation_key: Mapped[str] = mapped_column(String(250))
    provider: Mapped[str]
    model: Mapped[str | None]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cost: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    cost_kind: Mapped[str] = mapped_column(default="estimated")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("run_id", "operation_key"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        CheckConstraint("cost >= 0", name="usage_positive"),
        CheckConstraint("cost_kind IN ('estimated','reported')", name="cost_kind"),
    )


class AccountingAdjustment(ProjectRecord, Base):
    __tablename__ = "accounting_adjustments"
    usage_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    evidence_key: Mapped[str] = mapped_column(String(250), unique=True)
    actor: Mapped[str]
    reason: Mapped[str] = mapped_column(Text)
    method: Mapped[str]
    before: Mapped[dict[str, Any]] = mapped_column(JSONB)
    after: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("usage_id", "revision"),
        ForeignKeyConstraint(
            ["project_id", "usage_id"], ["research.usage.project_id", "research.usage.id"]
        ),
        CheckConstraint("revision > 0", name="positive_revision"),
    )


class Artifact(ProjectRecord, Base):
    __tablename__ = "artifacts"
    run_id: Mapped[uuid.UUID | None]
    task_id: Mapped[uuid.UUID | None]
    kind: Mapped[str]
    location: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "kind", "content_hash"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
    )


class AuditEvent(ProjectRecord, Base):
    __tablename__ = "audit_events"
    run_id: Mapped[uuid.UUID | None]
    task_id: Mapped[uuid.UUID | None]
    actor: Mapped[str]
    event: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
    )


class ResearchTaskDomain(ProjectRecord, Base):
    __tablename__ = "task_domains"
    task_id: Mapped[uuid.UUID]
    domain_id: Mapped[uuid.UUID]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "task_id", "domain_id"),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "domain_id"], ["research.domains.project_id", "research.domains.id"]
        ),
    )


class ProjectDocument(ProjectRecord, Base):
    __tablename__ = "project_documents"
    document_type: Mapped[str] = mapped_column(String(100))
    level: Mapped[str]
    scope_key: Mapped[str] = mapped_column(String(100))
    task_id: Mapped[uuid.UUID | None]
    domain_id: Mapped[uuid.UUID | None]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "document_type", "scope_key"),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "domain_id"], ["research.domains.project_id", "research.domains.id"]
        ),
        CheckConstraint(
            "(level = 'investigation' AND task_id IS NOT NULL AND domain_id IS NULL) OR (level = 'domain' AND domain_id IS NOT NULL AND task_id IS NULL) OR (level = 'strategic' AND task_id IS NULL AND domain_id IS NULL)",
            name="document_scope",
        ),
    )


class DocumentRevision(ProjectRecord, Base):
    __tablename__ = "document_revisions"
    document_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    event_key: Mapped[str] = mapped_column(String(250))
    trigger: Mapped[str]
    run_id: Mapped[uuid.UUID | None]
    title: Mapped[str] = mapped_column(Text)
    input_hash: Mapped[str] = mapped_column(String(64))
    template_hash: Mapped[str] = mapped_column(String(64))
    markdown_artifact_id: Mapped[uuid.UUID]
    json_artifact_id: Mapped[uuid.UUID]
    dependencies: Mapped[dict[str, str]] = mapped_column(JSONB)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("document_id", "revision"),
        UniqueConstraint("document_id", "event_key"),
        ForeignKeyConstraint(
            ["project_id", "document_id"],
            ["research.project_documents.project_id", "research.project_documents.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "markdown_artifact_id"],
            ["research.artifacts.project_id", "research.artifacts.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "json_artifact_id"],
            ["research.artifacts.project_id", "research.artifacts.id"],
        ),
        CheckConstraint("revision > 0", name="positive_revision"),
    )


class DocumentationEvent(ProjectRecord, Base):
    __tablename__ = "documentation_events"
    event_key: Mapped[str] = mapped_column(String(250))
    kind: Mapped[str]
    run_id: Mapped[uuid.UUID | None]
    task_id: Mapped[uuid.UUID | None]
    status: Mapped[str] = mapped_column(default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None]
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "event_key"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        CheckConstraint(
            "status IN ('pending','completed','failed') AND attempts >= 0", name="event_state"
        ),
    )


class InvestigationPlan(ProjectRecord, Base):
    __tablename__ = "investigation_plans"
    run_id: Mapped[uuid.UUID]
    event_key: Mapped[str] = mapped_column(String(250))
    stage: Mapped[str]
    status: Mapped[str] = mapped_column(default="proposed")
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB)
    applied_changes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "event_key"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        CheckConstraint("status IN ('proposed','applied','rejected')", name="plan_status"),
    )


class ResearchAssessment(ProjectRecord, Base):
    __tablename__ = "research_assessments"
    run_id: Mapped[uuid.UUID]
    event_key: Mapped[str] = mapped_column(String(250))
    target_type: Mapped[str]
    target_id: Mapped[str] = mapped_column(String(100))
    state: Mapped[str]
    rationale: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "event_key", "target_type", "target_id"),
        ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
    )


class TaskRevision(ProjectRecord, Base):
    __tablename__ = "task_revisions"
    task_id: Mapped[uuid.UUID]
    event_key: Mapped[str] = mapped_column(String(250))
    rationale: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("task_id", "event_key"),
        ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
    )


class ResearchPlan(ProjectRecord, Base):
    """A revision of a project's research plan (the dashboard's upfront planning).

    ``content`` holds the objective, scope and proposed investigations. A draft is
    edited in place; approval freezes it, and an amendment is a new revision based on
    an earlier one. Approval authorises no spending."""

    __tablename__ = "plans"
    revision: Mapped[int]
    status: Mapped[str] = mapped_column(String(20), default="draft")
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    based_on: Mapped[uuid.UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[str | None] = mapped_column(String(200))
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        UniqueConstraint("project_id", "revision"),
        CheckConstraint(
            "status IN ('draft','approved','superseded','discarded')", name="plan_status"
        ),
        Index(
            "uq_approved_project_plan",
            "project_id",
            unique=True,
            postgresql_where=text("status = 'approved'"),
        ),
    )


class ExecutionJob(ProjectRecord, Base):
    """A durable request for the worker: an execution of a frozen brief, the resume of
    an interrupted run, a bounded plan draft, or a sequence over an approved plan.

    The job references the authoritative run; it duplicates no evidence or accounting.
    ``owner``/``expires_at`` are the worker's lease on the job."""

    __tablename__ = "jobs"
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    request: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    authority: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    run_id: Mapped[uuid.UUID | None]
    plan_id: Mapped[uuid.UUID | None]
    item_key: Mapped[str | None] = mapped_column(String(80))
    sequence_id: Mapped[uuid.UUID | None]
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    owner: Mapped[str | None] = mapped_column(String(200))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (
        UniqueConstraint("project_id", "id"),
        CheckConstraint("kind IN ('execute','resume','plan','sequence')", name="job_kind"),
        CheckConstraint(
            "status IN ('queued','running','completed','failed','cancelled','interrupted',"
            "'paused')",
            name="job_status",
        ),
        Index("ix_jobs_status_created", "status", "created_at"),
    )
