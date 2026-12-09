"""position sizing mode: risk % or fixed margin per trade

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing tenants keep risk-% sizing; the fixed margin starts at 10 USDT.
    op.add_column(
        "tenant_settings",
        sa.Column("position_sizing", sa.String(16), nullable=False, server_default="RISK"),
    )
    op.add_column(
        "tenant_settings",
        sa.Column("fixed_margin_usdt", sa.Numeric(28, 10), nullable=False, server_default="10"),
    )


def downgrade() -> None:
    op.drop_column("tenant_settings", "fixed_margin_usdt")
    op.drop_column("tenant_settings", "position_sizing")
