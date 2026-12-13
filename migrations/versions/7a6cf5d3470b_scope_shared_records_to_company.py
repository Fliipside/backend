"""Store the company scope of each shared team record."""

import sqlalchemy as sa
from alembic import op

revision = "7a6cf5d3470b"
down_revision = "f16a8c329d04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("team_records", sa.Column("company_id", sa.Uuid(), nullable=True))
    op.execute("""
        UPDATE team_records AS record
        SET company_id = owner.company_id
        FROM users AS owner
        WHERE owner.id = record.owner_user_id
          AND owner.team_id = record.team_id
          AND owner.company_id IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_column("team_records", "company_id")
