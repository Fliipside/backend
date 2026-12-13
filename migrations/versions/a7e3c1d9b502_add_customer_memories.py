"""Store per-company memory state extracted by the AI service."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a7e3c1d9b502"
down_revision = "f16a8c329d04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_memories",
        sa.Column(
            "owner_user_id", sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True,
        ),
        sa.Column("company_name", sa.String(100), primary_key=True),
        sa.Column("state", postgresql.JSONB(), nullable=False),
        sa.Column("update_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("customer_memories")
