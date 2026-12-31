"""Allow revised bills in the database status constraint."""

from alembic import op

revision = "3dfc9b01a782"
down_revision = "b8d4e6f1a2c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    name = op.f("ck_bills_bill_status")
    op.drop_constraint(name, "bills", type_="check")
    op.create_check_constraint(
        name, "bills", "status IN ('DRAFT', 'SENT', 'PAID', 'SUPERSEDED', 'REVISED')"
    )


def downgrade() -> None:
    name = op.f("ck_bills_bill_status")
    op.drop_constraint(name, "bills", type_="check")
    op.create_check_constraint(
        name, "bills", "status IN ('DRAFT', 'SENT', 'PAID', 'SUPERSEDED')"
    )
