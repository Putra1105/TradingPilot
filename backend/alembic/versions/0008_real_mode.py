"""real-money mode: per-tenant execution mode, REAL guards, dashboard login

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = sa.Numeric(28, 10)


def upgrade() -> None:
    # Every existing tenant starts in PAPER: REAL is only ever chosen on the dashboard.
    op.add_column(
        "tenant_settings",
        sa.Column("execution_mode", sa.String(8), nullable=False, server_default="PAPER"),
    )
    op.add_column(
        "tenant_settings",
        sa.Column("live_max_margin_usdt", MONEY, nullable=False, server_default="10"),
    )
    op.add_column(
        "tenant_settings",
        sa.Column("live_daily_loss_limit_usdt", MONEY, nullable=False, server_default="20"),
    )
    op.add_column(
        "tenant_settings",
        sa.Column("live_max_open_positions", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "positions",
        sa.Column("is_live", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "dashboard_logins",
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("password_set_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("dashboard_logins")
    op.drop_column("positions", "is_live")
    op.drop_column("tenant_settings", "live_max_open_positions")
    op.drop_column("tenant_settings", "live_daily_loss_limit_usdt")
    op.drop_column("tenant_settings", "live_max_margin_usdt")
    op.drop_column("tenant_settings", "execution_mode")
