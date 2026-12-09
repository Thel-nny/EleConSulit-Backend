"""payment proofs: private files tenants upload for a bill

Revision ID: e7b3d2f4a8c1
Revises: d5a1c7e9f3b2
Create Date: 2026-12-09 15:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7b3d2f4a8c1"
down_revision: Union[str, Sequence[str], None] = "d5a1c7e9f3b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payment_proofs",
        sa.Column("proof_id", sa.Uuid(), nullable=False),
        sa.Column("bill_id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=50), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["bill_id"], ["bills.bill_id"], name=op.f("fk_payment_proofs_bill_id_bills"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"], ["users.user_id"],
            name=op.f("fk_payment_proofs_uploaded_by_users"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("proof_id", name=op.f("pk_payment_proofs")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_payment_proofs_storage_key")),
    )
    op.create_index(op.f("ix_payment_proofs_bill_id"), "payment_proofs", ["bill_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_payment_proofs_bill_id"), table_name="payment_proofs")
    op.drop_table("payment_proofs")
