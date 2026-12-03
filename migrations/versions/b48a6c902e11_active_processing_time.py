"""Persist active processing time separately from total elapsed time.

Revision ID: b48a6c902e11
Revises: 9d2b708c1a44
"""

import sqlalchemy as sa
from alembic import op

revision = "b48a6c902e11"
down_revision = "9d2b708c1a44"
branch_labels = None
depends_on = None


def upgrade():
    # NULL means legacy/unmeasured; do not rewrite historical duration or budgets.
    op.add_column("runs", sa.Column("active_seconds", sa.Float(), nullable=True), schema="research")
    op.add_column(
        "runs",
        sa.Column("active_started_at", sa.DateTime(timezone=True), nullable=True),
        schema="research",
    )
    op.create_check_constraint(
        "active_time_valid",
        "runs",
        "(active_seconds IS NULL OR (active_seconds >= 0 AND active_seconds < 'Infinity'::float8)) AND (active_started_at IS NULL OR active_seconds IS NOT NULL)",
        schema="research",
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM research.runs WHERE active_seconds IS NOT NULL OR active_started_at IS NOT NULL)"
        )
    ):
        raise RuntimeError(
            "Export and explicitly archive active processing timing before downgrade"
        )
    op.drop_constraint(op.f("ck_runs_active_time_valid"), "runs", schema="research", type_="check")
    op.drop_column("runs", "active_started_at", schema="research")
    op.drop_column("runs", "active_seconds", schema="research")
