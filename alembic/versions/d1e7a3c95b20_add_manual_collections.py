"""add manual collections (تحصيل يدوي في الوردية)

Revision ID: d1e7a3c95b20
Revises: c4d8e2f61a57
"""
import sqlalchemy as sa
from alembic import op

revision = "d1e7a3c95b20"
down_revision = "c4d8e2f61a57"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "manual_collections",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shift_id", sa.Integer(), sa.ForeignKey("shifts.id"), nullable=False),
        sa.Column("operator_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("amount_piastres", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("collected_at", sa.DateTime(), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount_piastres > 0", name="ck_manual_collections_amount_positive"),
    )
    op.create_index("ix_manual_collections_shift_id", "manual_collections", ["shift_id"])


def downgrade() -> None:
    op.drop_index("ix_manual_collections_shift_id", table_name="manual_collections")
    op.drop_table("manual_collections")
