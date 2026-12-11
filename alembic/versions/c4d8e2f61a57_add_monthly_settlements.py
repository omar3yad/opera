"""add monthly settlements (تسوية شهرية للانتظار والاشتراكات)

Revision ID: c4d8e2f61a57
Revises: b6c2e8f4a913
"""
import sqlalchemy as sa
from alembic import op

revision = "c4d8e2f61a57"
down_revision = "b6c2e8f4a913"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monthly_settlements",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("system_total_piastres", sa.BigInteger(), nullable=False),
        sa.Column("book_total_piastres", sa.BigInteger(), nullable=False),
        sa.Column("difference_piastres", sa.BigInteger(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("settled_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("settled_at", sa.DateTime(), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('PARKING', 'SUBSCRIPTIONS')", name="ck_monthly_settlements_kind"),
    )
    op.create_index(
        "uq_monthly_settlements_live",
        "monthly_settlements",
        ["kind", "month"],
        unique=True,
        postgresql_where=sa.text("cancelled_at IS NULL"),
    )
    op.create_table(
        "settlement_lines",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "settlement_id",
            sa.Integer(),
            sa.ForeignKey("monthly_settlements.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("user_name", sa.String(150), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("system_piastres", sa.BigInteger(), nullable=False),
        sa.Column("book_piastres", sa.BigInteger(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
    )
    op.create_index("ix_settlement_lines_settlement_id", "settlement_lines", ["settlement_id"])


def downgrade() -> None:
    op.drop_index("ix_settlement_lines_settlement_id", table_name="settlement_lines")
    op.drop_table("settlement_lines")
    op.drop_index("uq_monthly_settlements_live", table_name="monthly_settlements")
    op.drop_table("monthly_settlements")
