"""currency/timezone, logo, branches, reviews, reservations, delivery, offline order ids

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None

def s(name, default=''): return sa.Column(name, sa.String(), server_default=default, nullable=False)
def i(name, default='0'): return sa.Column(name, sa.Integer(), server_default=default, nullable=False)

def upgrade() -> None:
    with op.batch_alter_table('restaurant') as b:
        b.add_column(s('timezone', 'UTC')); b.add_column(s('logo'))
        b.add_column(sa.Column('org_id', sa.Integer(), nullable=True)); b.add_column(sa.Column('branch_of', sa.Integer(), nullable=True))
        b.add_column(i('delivery_on')); b.add_column(i('delivery_fee_cents')); b.add_column(i('delivery_min_cents'))
        b.add_column(i('reservations_on')); b.add_column(i('paper_mm', '80'))
    op.create_index('ix_restaurant_org_id', 'restaurant', ['org_id'])
    with op.batch_alter_table('item') as b: b.add_column(s('image'))
    with op.batch_alter_table('order') as b:
        b.add_column(s('phone')); b.add_column(s('address')); b.add_column(i('delivery_fee_cents')); b.add_column(sa.Column('request_id', sa.String(), nullable=True))
    op.create_index('ix_order_request_id', 'order', ['request_id'])
    op.create_table('org', sa.Column('id', sa.Integer(), primary_key=True), s('name'), s('owner_email'), sa.Column('created_at', sa.DateTime(), nullable=True))
    op.create_index('ix_org_owner_email', 'org', ['owner_email'])
    op.create_table('setting', sa.Column('key', sa.String(), primary_key=True), s('value'))
    op.create_table('review', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('restaurant_id', sa.Integer(), sa.ForeignKey('restaurant.id'), nullable=False),
        sa.Column('order_id', sa.Integer(), sa.ForeignKey('order.id'), nullable=False), sa.Column('item_id', sa.Integer(), nullable=False),
        sa.Column('rating', sa.Integer(), nullable=False), s('comment'), s('customer_name'), sa.Column('created_at', sa.DateTime(), nullable=True), sa.UniqueConstraint('order_id', 'item_id'))
    op.create_index('ix_review_restaurant_id', 'review', ['restaurant_id']); op.create_index('ix_review_item_id', 'review', ['item_id'])
    op.create_table('reservation', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('restaurant_id', sa.Integer(), sa.ForeignKey('restaurant.id'), nullable=False),
        s('code'), s('name'), s('phone'), s('email'), i('guests', '2'), sa.Column('at', sa.DateTime(), nullable=False), s('note'), s('status', 'pending'), s('table_no'), sa.Column('created_at', sa.DateTime(), nullable=True))
    op.create_index('ix_reservation_restaurant_id', 'reservation', ['restaurant_id']); op.create_index('ix_reservation_code', 'reservation', ['code'], unique=True)
    # pedido nuevo plan para sedes adicionales (si ya hay planes sembrados)
    op.execute("UPDATE restaurant SET timezone = 'Europe/Madrid' WHERE currency = 'EUR'")
