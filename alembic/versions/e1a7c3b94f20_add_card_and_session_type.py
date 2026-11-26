"""add card_type to parking_cards and session_type to parking_sessions

Revision ID: e1a7c3b94f20
Revises: c9f5e1a82d06
Create Date: 2026-11-26 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e1a7c3b94f20'
down_revision: Union[str, None] = 'c9f5e1a82d06'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('parking_cards', schema=None) as batch_op:
        batch_op.add_column(sa.Column('card_type', sa.String(length=16), nullable=False, server_default='REGULAR'))
        batch_op.create_index('ix_parking_cards_card_type', ['card_type'], unique=False)

    with op.batch_alter_table('parking_sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('session_type', sa.String(length=16), nullable=False, server_default='REGULAR'))
        batch_op.create_index('ix_parking_sessions_session_type', ['session_type'], unique=False)

    bind = op.get_bind()
    true_lit = 'TRUE' if bind.dialect.name == 'postgresql' else '1'
    op.execute(f"UPDATE parking_sessions SET session_type = 'SUBSCRIBER' WHERE is_subscribed = {true_lit}")

    if bind.dialect.name == 'postgresql':
        op.execute(
            "CREATE INDEX ix_sessions_active_club ON parking_sessions (session_type) "
            "WHERE exit_time IS NULL"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        op.execute("DROP INDEX IF EXISTS ix_sessions_active_club")

    with op.batch_alter_table('parking_sessions', schema=None) as batch_op:
        batch_op.drop_index('ix_parking_sessions_session_type')
        batch_op.drop_column('session_type')

    with op.batch_alter_table('parking_cards', schema=None) as batch_op:
        batch_op.drop_index('ix_parking_cards_card_type')
        batch_op.drop_column('card_type')
