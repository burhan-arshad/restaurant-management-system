"""Optional WiFi QR per restaurant

Revision ID: 0014
Revises: 0013
"""
from alembic import op
import sqlalchemy as sa

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

def upgrade() -> None:
    with op.batch_alter_table('restaurant') as b:
        b.add_column(sa.Column('wifi_on', sa.Integer(), nullable=False, server_default='0'))
        b.add_column(sa.Column('wifi_ssid', sa.String(), nullable=False, server_default=''))
        b.add_column(sa.Column('wifi_pass', sa.String(), nullable=False, server_default=''))
        b.add_column(sa.Column('wifi_sec', sa.String(), nullable=False, server_default='WPA'))
        b.add_column(sa.Column('wifi_hidden', sa.Integer(), nullable=False, server_default='0'))

def downgrade() -> None:
    with op.batch_alter_table('restaurant') as b:
        for c in ('wifi_hidden', 'wifi_sec', 'wifi_pass', 'wifi_ssid', 'wifi_on'): b.drop_column(c)
