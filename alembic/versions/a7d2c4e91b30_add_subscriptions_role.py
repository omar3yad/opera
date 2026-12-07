"""add SUBSCRIPTIONS user role (subscriptions clerk: renew only)

Revision ID: a7d2c4e91b30
Revises: f3c8a1d2e7b4
"""
from alembic import op

revision = "a7d2c4e91b30"
down_revision = "f3c8a1d2e7b4"
branch_labels = None
depends_on = None

OLD = "(role = 'OPERATOR' AND gate_number IS NOT NULL AND gate_number BETWEEN 1 AND 5) OR (role = 'ADMIN' AND gate_number IS NULL)"
NEW = ("(role = 'OPERATOR' AND gate_number IS NOT NULL AND gate_number BETWEEN 1 AND 5) "
       "OR (role IN ('ADMIN', 'SUBSCRIPTIONS') AND gate_number IS NULL)")


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # a new enum value must be committed before a constraint can use it
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE userrole ADD VALUE IF NOT EXISTS 'SUBSCRIPTIONS'")
    with op.batch_alter_table("users") as b:
        b.drop_constraint("ck_users_role_gate_consistency", type_="check")
        b.create_check_constraint("ck_users_role_gate_consistency", NEW)


def downgrade() -> None:
    # Postgres can't drop an enum value; clerks must be removed or changed first.
    with op.batch_alter_table("users") as b:
        b.drop_constraint("ck_users_role_gate_consistency", type_="check")
        b.create_check_constraint("ck_users_role_gate_consistency", OLD)
