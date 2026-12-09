"""email verification, room QR join codes and join requests

Revision ID: a09c74d3beb2
Revises: 4b3751741317
Create Date: 2026-12-07 20:10:22.173798

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a09c74d3beb2"
down_revision: Union[str, Sequence[str], None] = "4b3751741317"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- users: when the email was verified (NULL = not yet) ---
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    # Accounts that exist before this migration (admin, demo users) count as verified,
    # otherwise they would be locked out of every data endpoint.
    op.execute("UPDATE users SET email_verified_at = created_at")

    # --- rooms: the code on the submeter's QR sticker (only its HMAC) ---
    op.add_column("rooms", sa.Column("join_code_hash", sa.String(length=64), nullable=True))
    op.add_column("rooms", sa.Column("join_code_set_at", sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint(op.f("uq_rooms_join_code_hash"), "rooms", ["join_code_hash"])

    # --- email_verifications: 6-digit codes ---
    op.create_table(
        "email_verifications",
        sa.Column("verification_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"],
            name=op.f("fk_email_verifications_user_id_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("verification_id", name=op.f("pk_email_verifications")),
    )
    op.create_index(op.f("ix_email_verifications_user_id"), "email_verifications", ["user_id"])

    # --- join_requests: tenant scanned a sticker, landlord approves or declines ---
    op.create_table(
        "join_requests",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING", "APPROVED", "DECLINED",
                name="join_request_status", native_enum=False, length=20, create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["room_id"], ["rooms.room_id"],
            name=op.f("fk_join_requests_room_id_rooms"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["users.user_id"],
            name=op.f("fk_join_requests_tenant_id_users"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["users.user_id"],
            name=op.f("fk_join_requests_decided_by_users"), ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("request_id", name=op.f("pk_join_requests")),
    )
    op.create_index(op.f("ix_join_requests_room_id"), "join_requests", ["room_id"])
    op.create_index(op.f("ix_join_requests_tenant_id"), "join_requests", ["tenant_id"])
    # At most one PENDING request per tenant per room.
    op.create_index(
        "uq_join_requests_pending",
        "join_requests",
        ["tenant_id", "room_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
        sqlite_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_index("uq_join_requests_pending", table_name="join_requests")
    op.drop_index(op.f("ix_join_requests_tenant_id"), table_name="join_requests")
    op.drop_index(op.f("ix_join_requests_room_id"), table_name="join_requests")
    op.drop_table("join_requests")
    op.drop_index(op.f("ix_email_verifications_user_id"), table_name="email_verifications")
    op.drop_table("email_verifications")
    op.drop_constraint(op.f("uq_rooms_join_code_hash"), "rooms", type_="unique")
    op.drop_column("rooms", "join_code_set_at")
    op.drop_column("rooms", "join_code_hash")
    op.drop_column("users", "email_verified_at")
