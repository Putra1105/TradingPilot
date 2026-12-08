"""initial schema: tenants, signal sources, signals, orders, trade events

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = sa.Numeric(28, 10)
JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def _tenant_fk(table: str) -> sa.Column:
    return sa.Column(
        "tenant_id",
        sa.Uuid(),
        sa.ForeignKey("tenants.id", ondelete="CASCADE", name=f"fk_{table}_tenant_id_tenants"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_tenants"),
    )

    op.create_table(
        "signal_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        _tenant_fk("signal_sources"),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("external_chat_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_signal_sources"),
        sa.UniqueConstraint(
            "tenant_id", "kind", "external_chat_id", name="uq_signal_sources_tenant_kind_chat"
        ),
    )
    op.create_index("ix_signal_sources_tenant_id", "signal_sources", ["tenant_id"])

    op.create_table(
        "signals",
        sa.Column("id", sa.Uuid(), nullable=False),
        _tenant_fk("signals"),
        sa.Column(
            "source_id",
            sa.Uuid(),
            sa.ForeignKey(
                "signal_sources.id", ondelete="RESTRICT", name="fk_signals_source_id_signal_sources"
            ),
            nullable=False,
        ),
        sa.Column("external_message_id", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("reject_code", sa.String(64), nullable=True),
        sa.Column("reject_detail", sa.Text(), nullable=True),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("side", sa.String(8), nullable=True),
        sa.Column("entry_low", MONEY, nullable=True),
        sa.Column("entry_high", MONEY, nullable=True),
        sa.Column("stop_loss", MONEY, nullable=True),
        sa.Column("take_profits", JSON, nullable=True),
        sa.Column("leverage", sa.Integer(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_signals"),
        sa.UniqueConstraint(
            "tenant_id", "source_id", "external_message_id", name="uq_signals_tenant_source_message"
        ),
    )
    op.create_index("ix_signals_tenant_id", "signals", ["tenant_id"])
    op.create_index(
        "ix_signals_tenant_hash_received", "signals", ["tenant_id", "content_hash", "received_at"]
    )

    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        _tenant_fk("orders"),
        sa.Column(
            "signal_id",
            sa.Uuid(),
            sa.ForeignKey("signals.id", ondelete="RESTRICT", name="fk_orders_signal_id_signals"),
            nullable=False,
        ),
        sa.Column("client_order_id", sa.String(36), nullable=False),
        sa.Column("exchange", sa.String(32), nullable=False),
        sa.Column("is_paper", sa.Boolean(), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("order_type", sa.String(16), nullable=False),
        sa.Column("quantity", MONEY, nullable=False),
        sa.Column("price", MONEY, nullable=True),
        sa.Column("leverage", sa.Integer(), nullable=False),
        sa.Column("stop_loss", MONEY, nullable=False),
        sa.Column("take_profits", JSON, nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("exchange_order_id", sa.String(64), nullable=True),
        sa.Column("filled_quantity", MONEY, nullable=False),
        sa.Column("avg_fill_price", MONEY, nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_orders"),
        sa.UniqueConstraint(
            "tenant_id", "client_order_id", name="uq_orders_tenant_client_order_id"
        ),
        sa.UniqueConstraint("signal_id", name="uq_orders_signal_id"),
    )
    op.create_index("ix_orders_tenant_id", "orders", ["tenant_id"])

    op.create_table(
        "trade_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        _tenant_fk("trade_events"),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("from_state", sa.String(32), nullable=True),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("payload", JSON, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_trade_events"),
    )
    op.create_index(
        "ix_trade_events_tenant_entity", "trade_events", ["tenant_id", "entity_type", "entity_id"]
    )


def downgrade() -> None:
    op.drop_table("trade_events")
    op.drop_table("orders")
    op.drop_table("signals")
    op.drop_table("signal_sources")
    op.drop_table("tenants")
