"""default stop loss for signals that give none

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Off by default: signals without a stop loss keep being rejected until a tenant opts in.
    op.add_column(
        "tenant_settings",
        sa.Column(
            "default_stop_loss_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "tenant_settings",
        sa.Column("default_stop_loss_pct", sa.Numeric(28, 10), nullable=False, server_default="5"),
    )
    op.add_column(
        "signals",
        sa.Column("stop_loss_is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("signals", "stop_loss_is_default")
    op.drop_column("tenant_settings", "default_stop_loss_pct")
    op.drop_column("tenant_settings", "default_stop_loss_enabled")
