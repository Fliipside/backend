"""Add approved team membership and published conversation records."""

import sqlalchemy as sa
from alembic import op

revision = "f82ce60af201"
down_revision = "c4d2e8a1f9b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("team_id", sa.Uuid(), nullable=True))
    op.create_index("ix_users_team_id", "users", ["team_id"])
    op.create_unique_constraint("uq_customers_id_owner", "customers", ["id", "owner_user_id"])
    op.create_table(
        "team_records",
        sa.Column("owner_user_id", sa.Uuid(), primary_key=True),
        sa.Column("record_id", sa.String(100), primary_key=True),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("record_date", sa.Date(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["customer_id", "owner_user_id"],
            ["customers.id", "customers.owner_user_id"],
            name="fk_team_records_customer_owner",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_team_records_team_date", "team_records", ["team_id", "record_date"])


def downgrade() -> None:
    op.drop_table("team_records")
    op.drop_constraint("uq_customers_id_owner", "customers", type_="unique")
    op.drop_index("ix_users_team_id", table_name="users")
    op.drop_column("users", "team_id")
