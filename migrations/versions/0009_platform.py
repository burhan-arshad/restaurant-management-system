"""platform admin, agents, approval, payment proofs

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None

def s(name, default=''): return sa.Column(name, sa.String(), server_default=default, nullable=False)
def i(name, default='0'): return sa.Column(name, sa.Integer(), server_default=default, nullable=False)

def upgrade() -> None:
    op.create_table('platformaccount',
        sa.Column('id', sa.Integer(), primary_key=True), s('email'), s('name'), s('phone'), s('password_hash'), s('role', 'agent'),
        i('active', '1'), i('commission_pct'), s('code'), i('must_change_password'),
        s('totp_secret'), i('totp_enabled'), i('totp_last_step'), s('recovery_hashes'),
        sa.Column('created_at', sa.DateTime(), nullable=True), sa.Column('last_login', sa.DateTime(), nullable=True))
    op.create_index('ix_platformaccount_email', 'platformaccount', ['email'], unique=True)
    op.create_table('paymentproof',
        sa.Column('id', sa.Integer(), primary_key=True), sa.Column('restaurant_id', sa.Integer(), sa.ForeignKey('restaurant.id'), nullable=False),
        s('uploaded_by'), s('uploader_role'), i('amount_cents'), s('method', 'bank'), i('months', '1'), s('reference'), s('note'),
        s('file'), s('file_name'), s('content_type'), i('size'), s('status', 'pending'),
        sa.Column('created_at', sa.DateTime(), nullable=True), sa.Column('reviewed_at', sa.DateTime(), nullable=True), s('review_note'),
        sa.Column('payment_id', sa.Integer(), nullable=True))
    op.create_index('ix_paymentproof_restaurant_id', 'paymentproof', ['restaurant_id'])
    with op.batch_alter_table('restaurant') as b:
        b.add_column(s('contact_name')); b.add_column(s('phone')); b.add_column(s('city'))
        b.add_column(sa.Column('agent_id', sa.Integer(), nullable=True)); b.add_column(sa.Column('approved_at', sa.DateTime(), nullable=True))
    with op.batch_alter_table('user') as b: b.add_column(sa.Column('last_login', sa.DateTime(), nullable=True))
    with op.batch_alter_table('subpayment') as b:
        b.add_column(sa.Column('agent_id', sa.Integer(), nullable=True)); b.add_column(i('commission_cents'))
        b.add_column(sa.Column('commission_paid_at', sa.DateTime(), nullable=True))
    # los pedidos se consultan por restaurante y fecha: indice para cuando haya muchos
    op.create_index('ix_order_restaurant_created', 'order', ['restaurant_id', 'created_at'])

def downgrade() -> None:
    op.drop_index('ix_order_restaurant_created', table_name='order')
    with op.batch_alter_table('subpayment') as b:
        b.drop_column('agent_id'); b.drop_column('commission_cents'); b.drop_column('commission_paid_at')
    with op.batch_alter_table('user') as b: b.drop_column('last_login')
    with op.batch_alter_table('restaurant') as b:
        for c in ('contact_name', 'phone', 'city', 'agent_id', 'approved_at'): b.drop_column(c)
    op.drop_table('paymentproof'); op.drop_table('platformaccount')
