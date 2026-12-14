"""automatic translations of menu texts + generated interface languages

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table('translation', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('restaurant_id', sa.Integer(), nullable=False), sa.Column('kind', sa.String(), nullable=False),
                    sa.Column('ref_id', sa.Integer(), nullable=False), sa.Column('field', sa.String(), nullable=False), sa.Column('lang', sa.String(), nullable=False), sa.Column('text', sa.String(), nullable=False, server_default=''),
                    sa.UniqueConstraint('restaurant_id', 'kind', 'ref_id', 'field', 'lang'))
    op.create_index('ix_translation_restaurant_id', 'translation', ['restaurant_id'])
    op.create_table('uitext', sa.Column('lang', sa.String(), primary_key=True), sa.Column('data', sa.String(), nullable=False, server_default='{}'), sa.Column('created_at', sa.DateTime(), nullable=False))

def downgrade() -> None:
    op.drop_table('uitext'); op.drop_index('ix_translation_restaurant_id', 'translation'); op.drop_table('translation')
