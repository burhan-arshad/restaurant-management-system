"""Gemini API keys pool

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table('aikey', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('label', sa.String(), nullable=False, server_default=''), sa.Column('secret', sa.String(), nullable=False, server_default=''),
                    sa.Column('enabled', sa.Integer(), nullable=False, server_default='1'), sa.Column('daily_limit', sa.Integer(), nullable=False, server_default='0'), sa.Column('day', sa.String(), nullable=False, server_default=''),
                    sa.Column('used_today', sa.Integer(), nullable=False, server_default='0'), sa.Column('total_used', sa.Integer(), nullable=False, server_default='0'), sa.Column('errors', sa.Integer(), nullable=False, server_default='0'),
                    sa.Column('cooldown_until', sa.DateTime(), nullable=False), sa.Column('last_error', sa.String(), nullable=False, server_default=''), sa.Column('last_used', sa.DateTime(), nullable=True), sa.Column('created_at', sa.DateTime(), nullable=False))

def downgrade() -> None:
    op.drop_table('aikey')
