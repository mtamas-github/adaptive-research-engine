"""Evidence-first source versions and immutable passages; no historical row rewrites."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e01a48b7c531"
down_revision = "c739e20f6a10"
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
        "acquisition_documents",
        *common(),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("original_document_id", sa.Uuid()),
        sa.Column("raw_content_hash", sa.String(64), nullable=False),
        sa.Column("text_hash", sa.String(64), nullable=False),
        sa.Column("policy_hash", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column(
            "retrieved_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["research.projects.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "original_document_id"],
            ["research.source_documents.project_id", "research.source_documents.id"],
        ),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("source_id", "raw_content_hash", "policy_hash"),
        schema="research",
    )
    op.create_index(
        op.f("ix_acquisition_documents_project_id"),
        "acquisition_documents",
        ["project_id"],
        schema="research",
    )
    op.create_table(
        "source_passages",
        *common(),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("acquisition_document_id", sa.Uuid(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("text", sa.Text()),
        sa.Column("locator", sa.Text(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["research.projects.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "source_id"], ["research.sources.project_id", "research.sources.id"]
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "acquisition_document_id"],
            ["research.acquisition_documents.project_id", "research.acquisition_documents.id"],
        ),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("project_id", "id", "source_id"),
        sa.UniqueConstraint("acquisition_document_id", "start_offset", "end_offset"),
        sa.CheckConstraint(
            "start_offset >= 0 AND end_offset > start_offset", name="passage_offsets"
        ),
        schema="research",
    )
    op.create_index(
        op.f("ix_source_passages_project_id"), "source_passages", ["project_id"], schema="research"
    )
    op.add_column("evidence", sa.Column("passage_id", sa.Uuid()), schema="research")
    op.create_foreign_key(
        "fk_evidence_project_id_source_passages",
        "evidence",
        "source_passages",
        ["project_id", "passage_id", "source_id"],
        ["project_id", "id", "source_id"],
        source_schema="research",
        referent_schema="research",
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM research.acquisition_documents)")):
        raise RuntimeError("Cannot remove persisted evidence acquisition history")
    op.drop_constraint(
        "fk_evidence_project_id_source_passages",
        "evidence",
        schema="research",
        type_="foreignkey",
    )
    op.drop_column("evidence", "passage_id", schema="research")
    op.drop_table("source_passages", schema="research")
    op.drop_table("acquisition_documents", schema="research")
