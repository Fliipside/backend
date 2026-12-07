"""add customer contact, stage, extra and deals

Revision ID: c4d2e8a1f9b3
Revises: f3c9a2d7e481
Create Date: 2026-12-07 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c4d2e8a1f9b3'
down_revision: Union[str, Sequence[str], None] = 'f3c9a2d7e481'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 기존 고객은 연락처·이메일이 비고, 관계 단계는 첫 단계, 추가 정보는 빈 묶음이 된다.
    op.add_column('customers', sa.Column('phone', sa.String(length=30), nullable=True))
    op.add_column('customers', sa.Column('email', sa.String(length=320), nullable=True))
    op.add_column(
        'customers',
        sa.Column('stage', sa.String(length=20), server_default='relationship', nullable=False),
    )
    op.add_column(
        'customers',
        sa.Column(
            'extra',
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_table(
        'customer_deals',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('owner_user_id', sa.Uuid(), nullable=False),
        sa.Column('outcome', sa.String(length=10), nullable=False),
        sa.Column('amount', sa.BigInteger(), nullable=True),
        sa.Column('reason', sa.String(length=500), nullable=True),
        sa.Column('closed_on', sa.Date(), nullable=True),
        sa.Column('create_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['customer_id'], ['customers.id'],
            name=op.f('fk_customer_deals_customer_id_customers'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['owner_user_id'], ['users.id'],
            name=op.f('fk_customer_deals_owner_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_customer_deals')),
    )
    op.create_index(op.f('ix_customer_deals_customer_id'), 'customer_deals', ['customer_id'], unique=False)
    op.create_index(op.f('ix_customer_deals_owner_user_id'), 'customer_deals', ['owner_user_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_customer_deals_owner_user_id'), table_name='customer_deals')
    op.drop_index(op.f('ix_customer_deals_customer_id'), table_name='customer_deals')
    op.drop_table('customer_deals')
    op.drop_column('customers', 'extra')
    op.drop_column('customers', 'stage')
    op.drop_column('customers', 'email')
    op.drop_column('customers', 'phone')
