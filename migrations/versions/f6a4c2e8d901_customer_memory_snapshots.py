"""Store customer memory and resumable extraction results.

Revision ID: f6a4c2e8d901
Revises: 19d73bc4fa62
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "f6a4c2e8d901"
down_revision = "19d73bc4fa62"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "customer_memories",
        sa.Column("customer_id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "state",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text(
                '\'{"conversations":[],"people":[],"facts":[]}\'::jsonb'
            ),
        ),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_job_id", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column(
            "update_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id", "owner_user_id"],
            ["customers.id", "customers.owner_user_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_customer_memories_owner_user_id", "customer_memories", ["owner_user_id"]
    )
    op.add_column(
        "memory_ingest_jobs", sa.Column("extraction_result", postgresql.JSONB())
    )
    op.add_column("memory_ingest_jobs", sa.Column("base_revision", sa.Integer()))
    op.add_column("memory_ingest_jobs", sa.Column("lease_token", sa.Uuid()))
    op.add_column(
        "memory_ingest_jobs", sa.Column("retry_after_at", sa.DateTime(timezone=True))
    )


def downgrade():
    for name in ["retry_after_at", "lease_token", "base_revision", "extraction_result"]:
        op.drop_column("memory_ingest_jobs", name)
    op.drop_index("ix_customer_memories_owner_user_id", table_name="customer_memories")
    op.drop_table("customer_memories")
