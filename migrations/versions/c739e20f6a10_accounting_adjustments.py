"""Append-only accounting revisions. No historical financial data is changed."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c739e20f6a10"
down_revision = "b48a6c902e11"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "accounting_adjustments",
        sa.Column("usage_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("evidence_key", sa.String(250), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=False),
        sa.Column("after", postgresql.JSONB(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("provenance", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["project_id"], ["research.projects.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "usage_id"], ["research.usage.project_id", "research.usage.id"]
        ),
        sa.UniqueConstraint("evidence_key"),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("usage_id", "revision"),
        sa.CheckConstraint("revision > 0", name="positive_revision"),
        schema="research",
    )
    op.create_index(
        op.f("ix_accounting_adjustments_project_id"),
        "accounting_adjustments",
        ["project_id"],
        schema="research",
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM research.accounting_adjustments)")
    ):
        raise RuntimeError("Cannot remove accounting reconciliation history")
    op.drop_table("accounting_adjustments", schema="research")
