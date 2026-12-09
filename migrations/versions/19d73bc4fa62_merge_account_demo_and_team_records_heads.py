"""merge account demo and team records heads

Revision ID: 19d73bc4fa62
Revises: 8ca31e5f20bd, e24c4bf5632a
Create Date: 2026-12-09 22:11:52.841231

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '19d73bc4fa62'
down_revision: Union[str, Sequence[str], None] = ('8ca31e5f20bd', 'e24c4bf5632a')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
