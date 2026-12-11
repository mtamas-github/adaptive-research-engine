"""Run status ``waiting``: a programme execution paused while its child runs.

Only the ``run_status`` check constraint changes. The one-active-run index lists
``created``, ``running``, ``paused`` and ``review`` and so already excludes it.
"""

from alembic import op

revision = "5b1e7c2d9a40"
down_revision = "f3c2a9d14b07"
branch_labels = None
depends_on = None

OLD = "status IN ('created','running','paused','review','completed','cancelled','failed')"
NEW = "status IN ('created','running','paused','review','waiting','completed','cancelled','failed')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_runs_run_status"), "runs", schema="research", type_="check")
    op.create_check_constraint(op.f("ck_runs_run_status"), "runs", NEW, schema="research")


def downgrade() -> None:
    op.execute("UPDATE research.runs SET status = 'paused' WHERE status = 'waiting'")
    op.drop_constraint(op.f("ck_runs_run_status"), "runs", schema="research", type_="check")
    op.create_check_constraint(op.f("ck_runs_run_status"), "runs", OLD, schema="research")
