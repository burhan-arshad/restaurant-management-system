"""per-restaurant interface language

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None

def upgrade() -> None:
    with op.batch_alter_table('restaurant') as b: b.add_column(sa.Column('language', sa.String(), server_default='en', nullable=False))
    op.execute("UPDATE restaurant SET language = 'es' WHERE currency = 'EUR'")  # existing Spanish-speaking restaurants keep Spanish

def downgrade() -> None:
    with op.batch_alter_table('restaurant') as b: b.drop_column('language')
