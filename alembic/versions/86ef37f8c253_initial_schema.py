"""initial_schema

Revision ID: 86ef37f8c253
Revises:
Create Date: 2026-05-03 06:45:09.096792

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '86ef37f8c253'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'pumps',
        sa.Column('id', sa.String(64), primary_key=True),
        sa.Column('name', sa.String(128), nullable=False),
        sa.Column('description', sa.Text()),
        sa.Column('created_at', sa.Float()),
    )

    op.create_table(
        'history',
        sa.Column('id', sa.Integer, primary_key=True, autoincrement=True),
        sa.Column('ts', sa.Float()),
        sa.Column('time', sa.String(16)),
        sa.Column('pump_id', sa.String(64), nullable=False, server_default='cn1000-180-3'),
        sa.Column('vibration', sa.Float()),
        sa.Column('temperature', sa.Float()),
        sa.Column('pressure', sa.Float()),
        sa.Column('suction_pressure', sa.Float()),
        sa.Column('current', sa.Float()),
        sa.Column('health', sa.Float()),
        sa.Column('status', sa.String(32)),
    )
    op.create_index('idx_history_ts', 'history', ['ts'])
    op.create_index('idx_history_pump', 'history', ['pump_id'])

    op.create_table(
        'events',
        sa.Column('id', sa.Integer, primary_key=True, autoincrement=True),
        sa.Column('time', sa.String(16)),
        sa.Column('type', sa.String(32)),
        sa.Column('message', sa.Text()),
        sa.Column('ts', sa.Float()),
        sa.Column('pump_id', sa.String(64), nullable=False, server_default='cn1000-180-3'),
    )
    op.create_index('idx_events_ts', 'events', ['ts'])
    op.create_index('idx_events_pump', 'events', ['pump_id'])

    op.create_table(
        'audit_log',
        sa.Column('id', sa.Integer, primary_key=True, autoincrement=True),
        sa.Column('ts', sa.String(32)),
        sa.Column('username', sa.String(64)),
        sa.Column('ip', sa.String(64)),
        sa.Column('success', sa.Integer()),
        sa.Column('reason', sa.Text()),
    )

    op.create_table(
        'push_subscriptions',
        sa.Column('id', sa.Integer, primary_key=True, autoincrement=True),
        sa.Column('endpoint', sa.Text(), nullable=False, unique=True),
        sa.Column('p256dh', sa.Text(), nullable=False),
        sa.Column('auth', sa.Text(), nullable=False),
        sa.Column('username', sa.String(64)),
        sa.Column('created_at', sa.Float()),
    )


def downgrade() -> None:
    op.drop_table('push_subscriptions')
    op.drop_table('audit_log')
    op.drop_table('events')
    op.drop_table('history')
    op.drop_table('pumps')
