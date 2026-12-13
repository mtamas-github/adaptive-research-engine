"""Execution ownership on runs: the driver executing a run, its heartbeat and lease.

Additive and nullable: existing runs have no owner. A run without a live owner may
be resumed; its interrupted dispatches are charged as before.
"""

import sqlalchemy as sa
from alembic import op

revision = "8d4f2b6a1c37"
down_revision = "5b1e7c2d9a40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("owner", sa.String(200)), schema="research")
    op.add_column(
        "runs", sa.Column("owner_heartbeat_at", sa.DateTime(timezone=True)), schema="research"
    )
    op.add_column(
        "runs", sa.Column("owner_expires_at", sa.DateTime(timezone=True)), schema="research"
    )


def downgrade() -> None:
    op.drop_column("runs", "owner_expires_at", schema="research")
    op.drop_column("runs", "owner_heartbeat_at", schema="research")
    op.drop_column("runs", "owner", schema="research")
