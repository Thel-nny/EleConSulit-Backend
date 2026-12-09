"""recovery mobile number: users.mobile and texted verification codes

Revision ID: d5a1c7e9f3b2
Revises: c3e8f1a2b7d4
Create Date: 2026-12-09 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5a1c7e9f3b2"
down_revision: Union[str, Sequence[str], None] = "c3e8f1a2b7d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- users.mobile: verified number for password recovery by SMS (NULL = none) ---
    op.add_column("users", sa.Column("mobile", sa.String(length=16), nullable=True))
    op.create_unique_constraint(op.f("uq_users_mobile"), "users", ["mobile"])

    # --- mobile_verifications: 6-digit codes texted to a number being added ---
    op.create_table(
        "mobile_verifications",
        sa.Column("verification_id", sa.Uuid(), nullable=False),
        sa.Column("mobile", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"],
            name=op.f("fk_mobile_verifications_user_id_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("verification_id", name=op.f("pk_mobile_verifications")),
    )
    op.create_index(op.f("ix_mobile_verifications_user_id"), "mobile_verifications", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_mobile_verifications_user_id"), table_name="mobile_verifications")
    op.drop_table("mobile_verifications")
    op.drop_constraint(op.f("uq_users_mobile"), "users", type_="unique")
    op.drop_column("users", "mobile")
