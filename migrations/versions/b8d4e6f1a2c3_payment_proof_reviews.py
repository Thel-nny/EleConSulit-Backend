"""payment proof review state

Revision ID: b8d4e6f1a2c3
Revises: f4c2a9e1b6d3
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "b8d4e6f1a2c3"
down_revision: Union[str, Sequence[str], None] = "f4c2a9e1b6d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payment_proofs", sa.Column("review_status", sa.String(length=20), nullable=False, server_default="SUBMITTED"))
    op.add_column("payment_proofs", sa.Column("rejection_note", sa.String(length=255), nullable=True))
    op.add_column("payment_proofs", sa.Column("reviewed_by", sa.Uuid(), nullable=True))
    op.add_column("payment_proofs", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(op.f("fk_payment_proofs_reviewed_by_users"), "payment_proofs", "users", ["reviewed_by"], ["user_id"], ondelete="RESTRICT")


def downgrade() -> None:
    op.drop_constraint(op.f("fk_payment_proofs_reviewed_by_users"), "payment_proofs", type_="foreignkey")
    op.drop_column("payment_proofs", "reviewed_at")
    op.drop_column("payment_proofs", "reviewed_by")
    op.drop_column("payment_proofs", "rejection_note")
    op.drop_column("payment_proofs", "review_status")
