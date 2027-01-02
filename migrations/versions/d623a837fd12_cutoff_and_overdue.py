"""Allow pending cutoff snapshots with no invented consumption and overdue bills."""
from alembic import op

revision = "d623a837fd12"
down_revision = "3dfc9b01a782"
branch_labels = None
depends_on = None

FIELDS = ("current_reading_id", "previous_reading_kwh", "current_reading_kwh", "total_kwh",
          "rate_per_kwh", "electricity_charge", "total_amount")
OLD = "'DRAFT', 'SENT', 'PAID', 'SUPERSEDED', 'REVISED'"


def upgrade() -> None:
    status = op.f("ck_bills_bill_status")
    op.drop_constraint(status, "bills", type_="check")
    op.create_check_constraint(status, "bills", f"status IN ({OLD}, 'PENDING_READING', 'OVERDUE')")
    # Existing foreign keys already prohibit deleting referenced readings.
    op.execute("""
        CREATE FUNCTION guard_bill_boundary() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF EXISTS (SELECT FROM bills WHERE previous_reading_id = OLD.reading_id
                                       OR current_reading_id = OLD.reading_id) THEN
            RAISE EXCEPTION 'Saved billing boundary is locked' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER lock_bill_boundary BEFORE UPDATE OF reading_kwh, captured_at, submeter_id, status
        ON meter_readings FOR EACH ROW
        WHEN ((OLD.reading_kwh, OLD.captured_at, OLD.submeter_id, OLD.status)
          IS DISTINCT FROM (NEW.reading_kwh, NEW.captured_at, NEW.submeter_id, NEW.status))
        EXECUTE FUNCTION guard_bill_boundary()
    """)
    for field in FIELDS:
        op.alter_column("bills", field, nullable=True)
    op.create_check_constraint(
        op.f("ck_bills_billing_snapshot"), "bills",
        "(status = 'PENDING_READING' AND total_kwh IS NULL AND total_amount IS NULL "
        "AND electricity_charge IS NULL) OR (status <> 'PENDING_READING' AND "
        "previous_reading_kwh IS NOT NULL AND current_reading_id IS NOT NULL AND "
        "current_reading_kwh IS NOT NULL AND total_kwh IS NOT NULL AND "
        "(status = 'DRAFT' OR (rate_per_kwh IS NOT NULL AND electricity_charge IS NOT NULL "
        "AND total_amount IS NOT NULL)))",
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER lock_bill_boundary ON meter_readings")
    op.execute("DROP FUNCTION guard_bill_boundary()")
    # Refuse a lossy rollback if pending/overdue or unpriced snapshots still exist.
    status = op.f("ck_bills_bill_status")
    op.drop_constraint(op.f("ck_bills_billing_snapshot"), "bills", type_="check")
    op.drop_constraint(status, "bills", type_="check")
    op.create_check_constraint(status, "bills", f"status IN ({OLD})")
    for field in FIELDS:
        op.alter_column("bills", field, nullable=False)
