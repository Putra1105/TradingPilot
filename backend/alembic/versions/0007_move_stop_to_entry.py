"""move the stop to the entry once TP1 fills (breakeven)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Off by default: existing behaviour (the stop never moves) until a tenant opts in.
    op.add_column(
        "tenant_settings",
        sa.Column(
            "move_stop_to_entry_after_tp1",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "positions",
        sa.Column(
            "move_stop_to_entry_after_tp1",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column("positions", sa.Column("initial_stop_loss", sa.Numeric(28, 10), nullable=True))
    # Every stop so far is still the one the position opened with.
    op.execute("UPDATE positions SET initial_stop_loss = stop_loss")


def downgrade() -> None:
    op.drop_column("positions", "initial_stop_loss")
    op.drop_column("positions", "move_stop_to_entry_after_tp1")
    op.drop_column("tenant_settings", "move_stop_to_entry_after_tp1")
