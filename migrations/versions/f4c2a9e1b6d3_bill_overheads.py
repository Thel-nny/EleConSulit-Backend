"""bill overheads: landlord's reasons for their rate, provider rate and early period end on bills

Revision ID: f4c2a9e1b6d3
Revises: e7b3d2f4a8c1
Create Date: 2026-12-19 10:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4c2a9e1b6d3"
down_revision: Union[str, Sequence[str], None] = "e7b3d2f4a8c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bills", sa.Column("provider_rate_per_kwh", sa.Numeric(12, 4), nullable=True))
    op.add_column("bills", sa.Column("period_end", sa.Date(), nullable=True))
    op.create_table(
        "bill_overheads",
        sa.Column("overhead_id", sa.Uuid(), nullable=False),
        sa.Column("bill_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("reason", sa.String(length=20), nullable=False),
        sa.Column("amount_per_kwh", sa.Numeric(12, 4), nullable=True),
        sa.ForeignKeyConstraint(
            ["bill_id"], ["bills.bill_id"], name=op.f("fk_bill_overheads_bill_id_bills"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("overhead_id", name=op.f("pk_bill_overheads")),
        sa.UniqueConstraint("bill_id", "position", name=op.f("uq_bill_overheads_bill_id")),
    )
    op.create_index(op.f("ix_bill_overheads_bill_id"), "bill_overheads", ["bill_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_bill_overheads_bill_id"), table_name="bill_overheads")
    op.drop_table("bill_overheads")
    op.drop_column("bills", "period_end")
    op.drop_column("bills", "provider_rate_per_kwh")
