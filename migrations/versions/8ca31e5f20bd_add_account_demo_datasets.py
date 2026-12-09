"""Store account-scoped demo schedules, actions and introductions.

Revision ID: 8ca31e5f20bd
Revises: c4d2e8a1f9b3
"""
from alembic import op

revision = "8ca31e5f20bd"
down_revision = "c4d2e8a1f9b3"
branch_labels = None
depends_on = None

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS public.account_demo_datasets (
    owner_user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
    dataset_id text NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    PRIMARY KEY (owner_user_id, dataset_id)
)
"""


def upgrade() -> None:
    op.execute(CREATE_TABLE)


def downgrade() -> None:
    op.drop_table("account_demo_datasets", schema="public")
