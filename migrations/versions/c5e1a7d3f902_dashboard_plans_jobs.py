"""Dashboard storage: research plan revisions and durable worker jobs.

Additive only: two new tables. No existing row or column changes. Jobs reference
runs by id; evidence, accounting and outcomes stay in their existing tables.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c5e1a7d3f902"
down_revision = "8d4f2b6a1c37"
branch_labels = None
depends_on = None


def _record() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("provenance", postgresql.JSONB(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
    ]


def _keys(table: str) -> list[sa.Constraint]:
    return [
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["research.projects.id"],
            name=op.f(f"fk_{table}_project_id_projects"),
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "plans",
        *_record(),
        *_keys("plans"),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("based_on", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.String(200), nullable=True),
        sa.UniqueConstraint("project_id", "id", name=op.f("uq_plans_project_id_id")),
        sa.UniqueConstraint("project_id", "revision", name=op.f("uq_plans_project_id_revision")),
        sa.CheckConstraint(
            "status IN ('draft','approved','superseded','discarded')", name=op.f("ck_plans_plan_status")
        ),
        schema="research",
    )
    op.create_index(op.f("ix_plans_project_id"), "plans", ["project_id"], schema="research")
    op.create_index(
        "uq_approved_project_plan",
        "plans",
        ["project_id"],
        unique=True,
        schema="research",
        postgresql_where=sa.text("status = 'approved'"),
    )
    op.create_table(
        "jobs",
        *_record(),
        *_keys("jobs"),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("request", postgresql.JSONB(), nullable=False),
        sa.Column("authority", postgresql.JSONB(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("plan_id", sa.Uuid(), nullable=True),
        sa.Column("item_key", sa.String(80), nullable=True),
        sa.Column("sequence_id", sa.Uuid(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("owner", sa.String(200), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("project_id", "id", name=op.f("uq_jobs_project_id_id")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_jobs_idempotency_key")),
        sa.CheckConstraint(
            "kind IN ('execute','resume','plan','sequence')", name=op.f("ck_jobs_job_kind")
        ),
        sa.CheckConstraint(
            "status IN ('queued','running','completed','failed','cancelled','interrupted','paused')",
            name=op.f("ck_jobs_job_status"),
        ),
        schema="research",
    )
    op.create_index(op.f("ix_jobs_project_id"), "jobs", ["project_id"], schema="research")
    op.create_index("ix_jobs_status_created", "jobs", ["status", "created_at"], schema="research")


def downgrade() -> None:
    op.drop_table("jobs", schema="research")
    op.drop_table("plans", schema="research")
