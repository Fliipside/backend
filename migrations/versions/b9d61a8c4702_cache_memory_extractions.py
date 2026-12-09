"""Cache extracted content so history repair never re-extracts successful meetings.

Revision ID: b9d61a8c4702
Revises: a7b93d5e2081
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "b9d61a8c4702"
down_revision = "a7b93d5e2081"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("memory_ingest_jobs", sa.Column("stored_extraction", JSONB()))


def downgrade():
    op.drop_column("memory_ingest_jobs", "stored_extraction")
