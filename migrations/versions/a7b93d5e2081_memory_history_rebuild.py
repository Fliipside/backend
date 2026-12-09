"""Keep an unpublished, resumable chronological memory rebuild.

Revision ID: a7b93d5e2081
Revises: f6a4c2e8d901
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "a7b93d5e2081"
down_revision = "f6a4c2e8d901"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("customer_memories", sa.Column("rebuild_state", JSONB()))
    op.add_column("customer_memories", sa.Column("rebuild_remaining", JSONB()))


def downgrade():
    op.drop_column("customer_memories", "rebuild_remaining")
    op.drop_column("customer_memories", "rebuild_state")
