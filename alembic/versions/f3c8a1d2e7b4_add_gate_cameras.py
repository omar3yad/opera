"""add camera_system and gate_cameras (admin-managed edge cameras)

Revision ID: f3c8a1d2e7b4
Revises: e1a7c3b94f20
Create Date: 2026-11-29 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f3c8a1d2e7b4'
down_revision: Union[str, None] = 'e1a7c3b94f20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        'camera_system',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('master_enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('capture_timeout_s', sa.Float(), nullable=False, server_default='4.0'),
        sa.Column('save_exit_snapshot', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('updated_by_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        *_timestamps(),
    )
    op.create_table(
        'gate_cameras',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('gate_number', sa.SmallInteger(), nullable=False, unique=True),
        sa.Column('name', sa.String(80), nullable=False),
        sa.Column('direction', sa.String(8), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('snapshot_url', sa.String(500), nullable=True),
        sa.Column('auth_mode', sa.String(8), nullable=False, server_default='digest'),
        sa.Column('username', sa.String(80), nullable=True),
        sa.Column('password', sa.String(200), nullable=True),
        sa.Column('run_ocr', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('agent_conn_id', sa.String(40), nullable=True),
        sa.Column('agent_node_id', sa.String(64), nullable=True),
        sa.Column('agent_version', sa.String(32), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(), nullable=True),
        sa.Column('last_test_at', sa.DateTime(), nullable=True),
        sa.Column('last_test_status', sa.String(16), nullable=True),
        sa.Column('last_test_error', sa.String(255), nullable=True),
        sa.Column('last_test_plate', sa.String(64), nullable=True),
        sa.Column('last_test_confidence', sa.Float(), nullable=True),
        sa.Column('last_test_ms', sa.Float(), nullable=True),
        sa.Column('last_test_image_path', sa.String(255), nullable=True),
        *_timestamps(),
    )

    # Opera layout: gate 1 entry, gates 2 and 3 exit. All cameras start disabled.
    op.execute("INSERT INTO camera_system (id) VALUES (1)")
    cams = sa.table(
        'gate_cameras',
        sa.column('gate_number', sa.SmallInteger), sa.column('name', sa.String),
        sa.column('direction', sa.String), sa.column('run_ocr', sa.Boolean),
    )
    op.bulk_insert(cams, [
        {'gate_number': 1, 'name': 'كاميرا بوابة الدخول', 'direction': 'ENTRY', 'run_ocr': True},
        {'gate_number': 2, 'name': 'كاميرا بوابة الخروج 1', 'direction': 'EXIT', 'run_ocr': False},
        {'gate_number': 3, 'name': 'كاميرا بوابة الخروج 2', 'direction': 'EXIT', 'run_ocr': False},
    ])


def downgrade() -> None:
    op.drop_table('gate_cameras')
    op.drop_table('camera_system')
