"""Riders: delivery assignment, live location, GPS pin, Stripe online payment

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None

def upgrade() -> None:
    with op.batch_alter_table('restaurant') as b:
        b.add_column(sa.Column('stripe_on', sa.Integer(), nullable=False, server_default='0'))
        b.add_column(sa.Column('stripe_key', sa.String(), nullable=False, server_default=''))
        b.add_column(sa.Column('rest_lat', sa.Float(), nullable=True))
        b.add_column(sa.Column('rest_lng', sa.Float(), nullable=True))
    with op.batch_alter_table('order') as b:
        b.add_column(sa.Column('cust_lat', sa.Float(), nullable=True))
        b.add_column(sa.Column('cust_lng', sa.Float(), nullable=True))
        b.add_column(sa.Column('rider_id', sa.Integer(), nullable=True))
        b.add_column(sa.Column('rider_name', sa.String(), nullable=False, server_default=''))
        b.add_column(sa.Column('dstatus', sa.String(), nullable=False, server_default=''))
        b.add_column(sa.Column('rider_eta_min', sa.Integer(), nullable=False, server_default='0'))
        b.add_column(sa.Column('eta_set_at', sa.DateTime(), nullable=True))
        b.add_column(sa.Column('assigned_at', sa.DateTime(), nullable=True))
        b.add_column(sa.Column('picked_at', sa.DateTime(), nullable=True))
        b.add_column(sa.Column('delivered_at', sa.DateTime(), nullable=True))
        b.add_column(sa.Column('cust_ok', sa.Integer(), nullable=False, server_default='0'))
        b.add_column(sa.Column('stripe_session', sa.String(), nullable=False, server_default=''))
        b.create_index('ix_order_rider_id', ['rider_id'])
    op.create_table('riderpos',
        sa.Column('user_id', sa.Integer(), primary_key=True),
        sa.Column('restaurant_id', sa.Integer(), nullable=False),
        sa.Column('lat', sa.Float(), nullable=False), sa.Column('lng', sa.Float(), nullable=False),
        sa.Column('acc', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('updated_at', sa.DateTime(), nullable=False))
    op.create_index('ix_riderpos_restaurant_id', 'riderpos', ['restaurant_id'])

def downgrade() -> None:
    op.drop_table('riderpos')
    with op.batch_alter_table('order') as b:
        b.drop_index('ix_order_rider_id')
        for c in ('stripe_session', 'cust_ok', 'eta_set_at', 'delivered_at', 'picked_at', 'assigned_at', 'rider_eta_min', 'dstatus', 'rider_name', 'rider_id', 'cust_lng', 'cust_lat'): b.drop_column(c)
    with op.batch_alter_table('restaurant') as b:
        for c in ('rest_lng', 'rest_lat', 'stripe_key', 'stripe_on'): b.drop_column(c)
