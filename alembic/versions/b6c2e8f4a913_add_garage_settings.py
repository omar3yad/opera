"""add garage_settings (admin-editable garage capacity)

Revision ID: b6c2e8f4a913
Revises: a7d2c4e91b30
"""
import sqlalchemy as sa
from alembic import op

revision = "b6c2e8f4a913"
down_revision = "a7d2c4e91b30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "garage_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("capacity", sa.Integer(), nullable=False, server_default="1050"),
        sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("capacity > 0", name="ck_garage_settings_capacity_positive"),
    )
    op.execute("INSERT INTO garage_settings (id, capacity) VALUES (1, 1050)")


def downgrade() -> None:
    op.drop_table("garage_settings")
