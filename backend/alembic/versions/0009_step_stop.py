"""step the stop up one level at every take profit (entry after TP1, TP1 after TP2, ...)

Replaces the breakeven-only rule: the same flag now drives the stepped stop, so it is renamed.
The owner chose this as the standard behaviour, so it is switched on for every tenant.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "move_stop_to_entry_after_tp1"
NEW = "step_stop_after_tp"


def upgrade() -> None:
    op.alter_column("tenant_settings", OLD, new_column_name=NEW, server_default=sa.true())
    op.alter_column("positions", OLD, new_column_name=NEW)
    # Settings only: a position keeps the choice that was copied onto it when it opened.
    op.execute(f"UPDATE tenant_settings SET {NEW} = true")


def downgrade() -> None:
    op.alter_column("positions", NEW, new_column_name=OLD)
    op.alter_column("tenant_settings", NEW, new_column_name=OLD, server_default=sa.false())
