"""Add companies, administrator roles and audit events."""

import sqlalchemy as sa
from alembic import op

revision = "f16a8c329d04"
down_revision = "19d73bc4fa62"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
    )
    op.add_column("users", sa.Column("company_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_users_company", "users", "companies", ["company_id"], ["id"])
    op.create_index("ix_users_company_id", "users", ["company_id"])
    for role in ("is_company_admin", "is_platform_admin"):
        op.add_column("users", sa.Column(role, sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_check_constraint(
        "ck_users_company_admin_has_company", "users",
        "NOT is_company_admin OR company_id IS NOT NULL",
    )
    op.create_table(
        "admin_audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("admin_audit_events")
    op.drop_constraint("ck_users_company_admin_has_company", "users", type_="check")
    op.drop_column("users", "is_platform_admin")
    op.drop_column("users", "is_company_admin")
    op.drop_index("ix_users_company_id", table_name="users")
    op.drop_constraint("fk_users_company", "users", type_="foreignkey")
    op.drop_column("users", "company_id")
    op.drop_table("companies")
