"""Store team transcripts separately from list content."""

import sqlalchemy as sa
from alembic import op

revision = "e24c4bf5632a"
down_revision = "f82ce60af201"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("team_records", sa.Column("transcript", sa.JSON(), nullable=True))
    op.execute("""
        UPDATE team_records
        SET transcript = coalesce(content -> 'lines', '[]'::json),
            content = json_build_object(
                'title', content -> 'title',
                'kind', content -> 'kind',
                'fields', content -> 'fields'
            )
    """)
    op.alter_column("team_records", "transcript", nullable=False)
    op.create_index(
        "ix_team_records_team_page", "team_records",
        ["team_id", sa.text("record_date DESC"), "owner_user_id", "record_id"],
    )
    op.drop_index("ix_team_records_team_date", table_name="team_records")


def downgrade() -> None:
    op.execute("""
        UPDATE team_records
        SET content = json_build_object(
            'title', content -> 'title',
            'kind', content -> 'kind',
            'fields', content -> 'fields',
            'lines', transcript
        )
    """)
    op.create_index("ix_team_records_team_date", "team_records", ["team_id", "record_date"])
    op.drop_index("ix_team_records_team_page", table_name="team_records")
    op.drop_column("team_records", "transcript")
