"""settlements any time, several per month (تسوية في أي وقت وأكثر من مرة في الشهر)

A settlement now covers what was recorded up to the moment it was made
(covered_until). What is added later in the same month is settled by a new
settlement, so a month can have several live settlements.

Existing settlements keep covering everything their month has now.

Revision ID: e5a9c1d73f08
Revises: d1e7a3c95b20
"""
import sqlalchemy as sa
from alembic import op

revision = "e5a9c1d73f08"
down_revision = "d1e7a3c95b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("monthly_settlements", sa.Column("covered_from", sa.DateTime(), nullable=True))
    op.add_column("monthly_settlements", sa.Column("covered_until", sa.DateTime(), nullable=True))
    op.execute("UPDATE monthly_settlements SET covered_until = (now() AT TIME ZONE 'UTC')")
    op.alter_column("monthly_settlements", "covered_until", nullable=False)
    op.drop_index("uq_monthly_settlements_live", table_name="monthly_settlements")
    op.create_index("ix_monthly_settlements_kind_month", "monthly_settlements", ["kind", "month"])


def downgrade() -> None:
    op.drop_index("ix_monthly_settlements_kind_month", table_name="monthly_settlements")
    op.create_index(
        "uq_monthly_settlements_live",
        "monthly_settlements",
        ["kind", "month"],
        unique=True,
        postgresql_where=sa.text("cancelled_at IS NULL"),
    )
    op.drop_column("monthly_settlements", "covered_until")
    op.drop_column("monthly_settlements", "covered_from")
