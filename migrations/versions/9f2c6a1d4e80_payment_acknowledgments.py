"""payment proof review and stable payment acknowledgments

Revision ID: 9f2c6a1d4e80
Revises: e7b3d2f4a8c1
Create Date: 2026-12-29 21:45:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9f2c6a1d4e80"
down_revision: Union[str, Sequence[str], None] = "e7b3d2f4a8c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "payment_proofs",
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "APPROVED",
                "REJECTED",
                native_enum=False,
                length=10,
                create_constraint=True,
                name="payment_proof_status",
            ),
            server_default="PENDING",
            nullable=False,
        ),
    )
    op.add_column("payment_proofs", sa.Column("reviewed_by", sa.Uuid(), nullable=True))
    op.add_column("payment_proofs", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payment_proofs", sa.Column("payment_date", sa.Date(), nullable=True))
    op.create_foreign_key(
        op.f("fk_payment_proofs_reviewed_by_users"),
        "payment_proofs",
        "users",
        ["reviewed_by"],
        ["user_id"],
        ondelete="RESTRICT",
    )
    op.create_table(
        "payment_acknowledgments",
        sa.Column("acknowledgment_id", sa.Uuid(), nullable=False),
        sa.Column("bill_id", sa.Uuid(), nullable=False),
        sa.Column("proof_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("payer_name", sa.String(length=201), nullable=False),
        sa.Column("payee_name", sa.String(length=201), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("disclaimer", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["bill_id"], ["bills.bill_id"],
            name=op.f("fk_payment_acknowledgments_bill_id_bills"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["proof_id"], ["payment_proofs.proof_id"],
            name=op.f("fk_payment_acknowledgments_proof_id_payment_proofs"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("acknowledgment_id", name=op.f("pk_payment_acknowledgments")),
        sa.UniqueConstraint("bill_id", name=op.f("uq_payment_acknowledgments_bill_id")),
        sa.UniqueConstraint("proof_id", name=op.f("uq_payment_acknowledgments_proof_id")),
    )


def downgrade() -> None:
    op.drop_table("payment_acknowledgments")
    op.drop_constraint(op.f("fk_payment_proofs_reviewed_by_users"), "payment_proofs", type_="foreignkey")
    op.drop_column("payment_proofs", "payment_date")
    op.drop_column("payment_proofs", "reviewed_at")
    op.drop_column("payment_proofs", "reviewed_by")
    op.drop_column("payment_proofs", "status")
