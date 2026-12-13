"""Store extracted conversation memory and pgvector chunks."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

revision = "7a4e0c9f5b12"
down_revision = "f16a8c329d04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("memory_ingest_jobs", sa.Column("retry_at", sa.DateTime(timezone=True)))
    op.create_table(
        "memory_conversations",
        sa.Column("job_id", sa.Uuid(), primary_key=True),
        sa.Column("extraction_model", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["memory_ingest_jobs.id"], ondelete="CASCADE"),
    )
    for table_name in ("memory_people", "memory_facts"):
        op.create_table(
            table_name,
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("source_job_id", sa.Uuid(), nullable=False),
            sa.Column("data", JSONB(), nullable=False),
            sa.ForeignKeyConstraint(["source_job_id"], ["memory_conversations.job_id"], ondelete="CASCADE"),
        )
        op.create_index(f"ix_{table_name}_source_job_id", table_name, ["source_job_id"])
    op.create_table(
        "memory_chunks",
        sa.Column("job_id", sa.Uuid(), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embed_text", sa.Text(), nullable=False),
        sa.Column("start", sa.Float(), nullable=False),
        sa.Column("end", sa.Float(), nullable=False),
        sa.Column("utterance_ids", JSONB(), nullable=False),
        sa.Column("vector", Vector(1024), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["memory_conversations.job_id"], ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("memory_chunks")
    op.drop_table("memory_facts")
    op.drop_table("memory_people")
    op.drop_table("memory_conversations")
    op.drop_column("memory_ingest_jobs", "retry_at")
