"""Versioned investigation plans, assessments and task history.

Revision ID: 9d2b708c1a44
Revises: 6e61d55ebdb9
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "9d2b708c1a44"
down_revision = "6e61d55ebdb9"
branch_labels = None
depends_on = None


def upgrade():
    def common():
        return [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("project_id", sa.Uuid(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("provenance", postgresql.JSONB(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["project_id"], ["research.projects.id"]),
            sa.UniqueConstraint("project_id", "id"),
        ]

    op.create_table(
        "investigation_plans",
        *common(),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.String(250), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("context", postgresql.JSONB(), nullable=False),
        sa.Column("applied_changes", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        sa.UniqueConstraint("project_id", "event_key"),
        sa.CheckConstraint("status IN ('proposed','applied','rejected')", name="plan_status"),
        schema="research",
    )
    op.create_table(
        "research_assessments",
        *common(),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.String(250), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(100), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"], ["research.runs.project_id", "research.runs.id"]
        ),
        sa.UniqueConstraint("project_id", "event_key", "target_type", "target_id"),
        schema="research",
    )
    op.create_table(
        "task_revisions",
        *common(),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.String(250), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "task_id"], ["research.tasks.project_id", "research.tasks.id"]
        ),
        sa.UniqueConstraint("task_id", "event_key"),
        schema="research",
    )
    for name in ("investigation_plans", "research_assessments", "task_revisions"):
        op.create_index(f"ix_{name}_project_id", name, ["project_id"], schema="research")
    op.alter_column("usage", "task_id", nullable=True, schema="research")
    op.drop_constraint(op.f("ck_tasks_task_status"), "tasks", schema="research", type_="check")
    op.create_check_constraint(
        "task_status",
        "tasks",
        "status IN ('pending','running','completed','failed','blocked','cancelled','deferred')",
        schema="research",
    )


def downgrade():
    # Keep receipts and history intact: downgrade requires no new feature data.
    connection = op.get_bind()
    if connection.scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM research.usage WHERE task_id IS NULL) OR EXISTS(SELECT 1 FROM research.tasks WHERE status='deferred') OR EXISTS(SELECT 1 FROM research.investigation_plans) OR EXISTS(SELECT 1 FROM research.research_assessments) OR EXISTS(SELECT 1 FROM research.task_revisions)"
        )
    ):
        raise RuntimeError("Export and explicitly archive strategic planning data before downgrade")
    op.drop_constraint(op.f("ck_tasks_task_status"), "tasks", schema="research", type_="check")
    op.create_check_constraint(
        "task_status",
        "tasks",
        "status IN ('pending','running','completed','failed','blocked','cancelled')",
        schema="research",
    )
    op.alter_column("usage", "task_id", nullable=False, schema="research")
    for name in ("task_revisions", "research_assessments", "investigation_plans"):
        op.drop_table(name, schema="research")
