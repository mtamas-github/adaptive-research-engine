"""Link-following: immutable link discovery records and mutable link execution state.

Additive only: two new tables; no existing row or column changes.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f3c2a9d14b07"
down_revision = "e01a48b7c531"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True),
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
    ]


def upgrade():
    op.create_table(
        "document_links",
        *common(),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("acquisition_document_id", sa.Uuid(), nullable=False),
        sa.Column("passage_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("href", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("anchor_text", sa.Text(), nullable=False),
        sa.Column("heading", sa.Text()),
        sa.Column("context", sa.Text(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("navigation", sa.Boolean(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["research.projects.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "acquisition_document_id"],
            ["research.acquisition_documents.project_id", "research.acquisition_documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "passage_id"],
            ["research.source_passages.project_id", "research.source_passages.id"],
        ),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("acquisition_document_id", "ordinal"),
        sa.CheckConstraint("start_offset >= 0 AND end_offset >= start_offset", name="link_offsets"),
        schema="research",
    )
    op.create_index(
        op.f("ix_document_links_project_id"), "document_links", ["project_id"], schema="research"
    )
    op.create_table(
        "link_states",
        *common(),
        sa.Column("policy_hash", sa.String(64), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("offers", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("criterion_ids", postgresql.JSONB(), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.ForeignKeyConstraint(["project_id"], ["research.projects.id"]),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("project_id", "policy_hash", "url"),
        sa.CheckConstraint(
            "status IN ('offered', 'selected', 'fetched', 'failed', 'denied')",
            name="link_status",
        ),
        schema="research",
    )
    op.create_index(
        op.f("ix_link_states_project_id"), "link_states", ["project_id"], schema="research"
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM research.document_links)")):
        raise RuntimeError("Cannot remove persisted link discovery history")
    op.drop_table("link_states", schema="research")
    op.drop_table("document_links", schema="research")
