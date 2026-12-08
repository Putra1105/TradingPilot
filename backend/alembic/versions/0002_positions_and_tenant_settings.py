"""paper positions and per-tenant risk settings

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = sa.Numeric(28, 10)
JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "tenant_settings",
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey(
                "tenants.id", ondelete="CASCADE", name="fk_tenant_settings_tenant_id_tenants"
            ),
            nullable=False,
        ),
        sa.Column("paper_starting_balance", MONEY, nullable=False),
        sa.Column("risk_per_trade_pct", MONEY, nullable=False),
        sa.Column("max_leverage", sa.Integer(), nullable=False),
        sa.Column("default_leverage", sa.Integer(), nullable=False),
        sa.Column("max_stop_loss_distance_pct", MONEY, nullable=False),
        sa.Column("max_signal_age_seconds", sa.Integer(), nullable=False),
        sa.Column("allowed_symbols", JSON, nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("tenant_id", name="pk_tenant_settings"),
    )

    op.create_table(
        "positions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE", name="fk_positions_tenant_id_tenants"),
            nullable=False,
        ),
        sa.Column(
            "signal_id",
            sa.Uuid(),
            sa.ForeignKey("signals.id", ondelete="RESTRICT", name="fk_positions_signal_id_signals"),
            nullable=False,
        ),
        sa.Column(
            "order_id",
            sa.Uuid(),
            sa.ForeignKey("orders.id", ondelete="RESTRICT", name="fk_positions_order_id_orders"),
            nullable=False,
        ),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("entry_price", MONEY, nullable=False),
        sa.Column("quantity", MONEY, nullable=False),
        sa.Column("remaining_quantity", MONEY, nullable=False),
        sa.Column("leverage", sa.Integer(), nullable=False),
        sa.Column("stop_loss", MONEY, nullable=False),
        sa.Column("take_profits", JSON, nullable=False),
        sa.Column("take_profits_hit", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("close_reason", sa.String(32), nullable=True),
        sa.Column("realized_pnl", MONEY, nullable=False),
        sa.Column("last_mark_price", MONEY, nullable=True),
        sa.Column("last_mark_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_positions"),
        sa.UniqueConstraint("order_id", name="uq_positions_order_id"),
    )
    op.create_index("ix_positions_tenant_status", "positions", ["tenant_id", "status"])


def downgrade() -> None:
    op.drop_table("positions")
    op.drop_table("tenant_settings")
