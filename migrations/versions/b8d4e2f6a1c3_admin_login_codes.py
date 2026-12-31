"""admin login codes

Revision ID: b8d4e2f6a1c3
Revises: e3d719fc041a
Create Date: 2026-12-31

"""
import sqlalchemy as sa
from alembic import op

revision = "b8d4e2f6a1c3"
down_revision = "e3d719fc041a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- admin_login_codes: second factor emailed to administrators at sign-in ---
    # Same columns as the other code tables, its own table so codes never cancel each other.
    op.create_table(
        "admin_login_codes",
        sa.Column("code_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"],
            name=op.f("fk_admin_login_codes_user_id_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code_id", name=op.f("pk_admin_login_codes")),
    )
    op.create_index(op.f("ix_admin_login_codes_user_id"), "admin_login_codes", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_admin_login_codes_user_id"), table_name="admin_login_codes")
    op.drop_table("admin_login_codes")
