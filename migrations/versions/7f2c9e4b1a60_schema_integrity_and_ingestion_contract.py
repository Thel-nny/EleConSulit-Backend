"""schema integrity rules and device ingestion contract (CAP-80)

Adds what the CAP-80 acceptance criteria need on top of the existing tables:

- updated_at on every table whose rows can change, kept current by a trigger
- case-insensitive unique email
- CHECK constraints: no negative amounts, ordered date ranges, SHA-256 hex
  formats, an ACCEPTED reading has kWh, a FLAGGED reading has a reason, bill
  charge = round(kWh x rate, 2)
- no overlapping tenant assignments per room, no overlapping rates per provider
- device ingestion: devices.last_nonce, meter_readings.nonce / image_sha256,
  unique (device_id, nonce)
- triggers: a reading's device is on that reading's submeter; a bill's period,
  readings and revised bill belong to the same property/room/tenant; a bill
  that is no longer DRAFT keeps its amounts; audit_logs is append-only

Postgres only (the app's database). Tests on SQLite get the portable part of
these rules from the models; tests/test_postgres_schema.py checks the rest.

If this fails on an existing database, it is because existing rows break a new
rule (for example, two users whose emails differ only in case, or a FLAGGED
reading with no reason). Fix those rows, then run it again.

Revision ID: 7f2c9e4b1a60
Revises: 4b3751741317
Create Date: 2026-12-09 10:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7f2c9e4b1a60"
down_revision: Union[str, Sequence[str], None] = "4b3751741317"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Every table whose rows can change. audit_logs is not here: it is append-only.
MUTABLE_TABLES = [
    "users",
    "properties",
    "rooms",
    "submeters",
    "tenant_assignments",
    "devices",
    "meter_readings",
    "forecasts",
    "billing_periods",
    "bills",
    "utility_rates",
]

# (table, constraint name without the ck_<table>_ prefix, condition).
# The first part matches the CheckConstraints in app/models; the rest are Postgres only.
CHECKS = [
    ("users", "email_not_blank", "trim(email) <> ''"),
    ("properties", "cutoff_day_range", "cutoff_day IS NULL OR cutoff_day BETWEEN 1 AND 31"),
    ("submeters", "num_digits_positive", "num_digits > 0"),
    ("submeters", "decimal_places_range", "decimal_places >= 0 AND decimal_places < num_digits"),
    ("submeters", "max_load_positive", "max_load_kw > 0"),
    ("submeters", "initial_reading_not_negative", "initial_reading_kwh >= 0"),
    ("tenant_assignments", "end_not_before_start", "end_date IS NULL OR end_date >= start_date"),
    ("devices", "key_hash_is_sha256", "length(device_key_hash) = 64"),
    ("devices", "last_nonce_not_negative", "last_nonce >= 0"),
    ("meter_readings", "accepted_has_kwh", "status <> 'ACCEPTED' OR reading_kwh IS NOT NULL"),
    (
        "meter_readings",
        "flagged_has_reason",
        "status <> 'FLAGGED' OR (flag_reason IS NOT NULL AND trim(flag_reason) <> '')",
    ),
    ("meter_readings", "kwh_not_negative", "reading_kwh IS NULL OR reading_kwh >= 0"),
    ("meter_readings", "ocr_confidence_range", "ocr_confidence IS NULL OR ocr_confidence BETWEEN 0 AND 100"),
    ("meter_readings", "nonce_positive", "nonce IS NULL OR nonce > 0"),
    ("meter_readings", "image_sha256_length", "image_sha256 IS NULL OR length(image_sha256) = 64"),
    ("forecasts", "period_order", "period_end >= period_start"),
    (
        "forecasts",
        "kwh_not_negative",
        "(consumption_to_date_kwh IS NULL OR consumption_to_date_kwh >= 0)"
        " AND (projected_kwh IS NULL OR projected_kwh >= 0)",
    ),
    (
        "forecasts",
        "cost_range_ordered",
        "projected_cost_low IS NULL OR projected_cost_mean IS NULL OR projected_cost_high IS NULL"
        " OR (projected_cost_low >= 0 AND projected_cost_low <= projected_cost_mean"
        " AND projected_cost_mean <= projected_cost_high)",
    ),
    (
        "forecasts",
        "ready_has_range",
        "status <> 'READY' OR (projected_cost_low IS NOT NULL AND projected_cost_mean IS NOT NULL"
        " AND projected_cost_high IS NOT NULL)",
    ),
    ("billing_periods", "period_order", "end_date >= start_date"),
    (
        "billing_periods",
        "amounts_not_negative",
        "(main_bill_amount IS NULL OR main_bill_amount >= 0)"
        " AND (main_meter_kwh IS NULL OR main_meter_kwh >= 0)"
        " AND (effective_rate_per_kwh IS NULL OR effective_rate_per_kwh >= 0)",
    ),
    (
        "bills",
        "amounts_not_negative",
        "previous_reading_kwh >= 0 AND current_reading_kwh >= 0 AND total_kwh >= 0"
        " AND rate_per_kwh >= 0 AND electricity_charge >= 0 AND total_amount >= 0",
    ),
    (
        "bills",
        "version_chain",
        "(version = 1 AND revises_bill_id IS NULL) OR (version > 1 AND revises_bill_id IS NOT NULL)",
    ),
    ("utility_rates", "rate_not_negative", "rate_per_kwh >= 0"),
    ("utility_rates", "range_order", "effective_to IS NULL OR effective_to >= effective_from"),
    # Postgres only (regular expressions; numeric round matching billing_math).
    ("devices", "key_hash_hex", "device_key_hash ~ '^[0-9a-f]{64}$'"),
    ("meter_readings", "image_sha256_hex", "image_sha256 IS NULL OR image_sha256 ~ '^[0-9a-f]{64}$'"),
    ("bills", "charge_rounding", "electricity_charge = round(total_kwh * rate_per_kwh, 2)"),
]

# Error code 23514 (check_violation) so the app sees these as IntegrityError.
FUNCTIONS = {
    "touch_updated_at": """
BEGIN
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;""",
    "reject_audit_change": """
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege';
END;""",
    "check_reading_device": """
BEGIN
    IF NEW.device_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM devices d
        WHERE d.device_id = NEW.device_id AND d.submeter_id = NEW.submeter_id
    ) THEN
        RAISE EXCEPTION 'device % is not on submeter %', NEW.device_id, NEW.submeter_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;""",
    "check_bill_references": """
DECLARE
    v_property uuid;
    v_submeter uuid;
BEGIN
    SELECT r.property_id, s.submeter_id INTO v_property, v_submeter
    FROM tenant_assignments a
    JOIN rooms r ON r.room_id = a.room_id
    LEFT JOIN submeters s ON s.room_id = r.room_id
    WHERE a.assignment_id = NEW.assignment_id;

    IF NOT EXISTS (
        SELECT 1 FROM billing_periods p
        WHERE p.billing_period_id = NEW.billing_period_id AND p.property_id = v_property
    ) THEN
        RAISE EXCEPTION 'billing period is for another property than the tenant''s room'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM meter_readings m
        WHERE m.reading_id = NEW.current_reading_id
          AND m.submeter_id = v_submeter AND m.status = 'ACCEPTED'
    ) THEN
        RAISE EXCEPTION 'current reading is not an accepted reading of the tenant''s submeter'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.previous_reading_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM meter_readings m
        WHERE m.reading_id = NEW.previous_reading_id
          AND m.submeter_id = v_submeter AND m.status = 'ACCEPTED'
    ) THEN
        RAISE EXCEPTION 'previous reading is not an accepted reading of the tenant''s submeter'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.revises_bill_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM bills b
        WHERE b.bill_id = NEW.revises_bill_id
          AND b.assignment_id = NEW.assignment_id
          AND b.billing_period_id = NEW.billing_period_id
          AND b.version < NEW.version
    ) THEN
        RAISE EXCEPTION 'a revision must revise an earlier bill for the same tenant and period'
            USING ERRCODE = 'check_violation';
    END IF;

    RETURN NEW;
END;""",
    "freeze_issued_bill": """
BEGIN
    IF OLD.status <> 'DRAFT' AND (
        NEW.status = 'DRAFT'
        OR (NEW.assignment_id, NEW.billing_period_id, NEW.version, NEW.revises_bill_id,
            NEW.previous_reading_id, NEW.current_reading_id,
            NEW.previous_reading_kwh, NEW.current_reading_kwh, NEW.total_kwh,
            NEW.rate_per_kwh, NEW.electricity_charge, NEW.total_amount, NEW.due_date)
           IS DISTINCT FROM
           (OLD.assignment_id, OLD.billing_period_id, OLD.version, OLD.revises_bill_id,
            OLD.previous_reading_id, OLD.current_reading_id,
            OLD.previous_reading_kwh, OLD.current_reading_kwh, OLD.total_kwh,
            OLD.rate_per_kwh, OLD.electricity_charge, OLD.total_amount, OLD.due_date)
    ) THEN
        RAISE EXCEPTION 'bill % was already sent; issue a new version instead of changing it', OLD.bill_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;""",
}


def _ck(table: str, name: str) -> str:
    return op.f(f"ck_{table}_{name}")


def _schema() -> str:
    """The schema the tables are in, quoted, for the functions' search_path."""
    if op.get_context().as_sql:  # offline (--sql) mode has no connection
        return '"public"'
    name = op.get_bind().exec_driver_sql("SELECT current_schema()").scalar()
    return '"' + name.replace('"', '""') + '"'


def upgrade() -> None:
    # Columns.
    for table in MUTABLE_TABLES:
        op.add_column(
            table,
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    op.add_column("devices", sa.Column("last_nonce", sa.BigInteger(), server_default="0", nullable=False))
    op.add_column("meter_readings", sa.Column("image_sha256", sa.String(length=64), nullable=True))
    op.add_column("meter_readings", sa.Column("nonce", sa.BigInteger(), nullable=True))

    # Uniqueness.
    op.create_index("uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True)
    op.create_unique_constraint(op.f("uq_meter_readings_device_id"), "meter_readings", ["device_id", "nonce"])

    # Checks.
    for table, name, condition in CHECKS:
        op.create_check_constraint(_ck(table, name), table, condition)

    # No overlapping date ranges. '[]': both ends are inclusive days.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        "ALTER TABLE tenant_assignments ADD CONSTRAINT ex_tenant_assignments_no_overlap"
        " EXCLUDE USING gist (room_id WITH =, daterange(start_date, end_date, '[]') WITH &&)"
    )
    op.execute(
        "ALTER TABLE utility_rates ADD CONSTRAINT ex_utility_rates_no_overlap"
        " EXCLUDE USING gist (provider WITH =, daterange(effective_from, effective_to, '[]') WITH &&)"
    )

    # Functions and triggers.
    search_path = f"{_schema()}, pg_catalog"
    for name, body in FUNCTIONS.items():
        op.execute(
            f"CREATE FUNCTION eleconsulit_{name}() RETURNS trigger LANGUAGE plpgsql"
            f" SET search_path = {search_path} AS $fn${body}\n$fn$"
        )

    for table in MUTABLE_TABLES:
        op.execute(
            f"CREATE TRIGGER touch_updated_at BEFORE UPDATE ON {table}"
            " FOR EACH ROW EXECUTE FUNCTION eleconsulit_touch_updated_at()"
        )
    op.execute(
        "CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs"
        " FOR EACH STATEMENT EXECUTE FUNCTION eleconsulit_reject_audit_change()"
    )
    op.execute(
        "CREATE TRIGGER reading_device_on_submeter BEFORE INSERT OR UPDATE OF device_id, submeter_id"
        " ON meter_readings FOR EACH ROW EXECUTE FUNCTION eleconsulit_check_reading_device()"
    )
    op.execute(
        "CREATE TRIGGER bill_references_match BEFORE INSERT OR UPDATE OF assignment_id, billing_period_id,"
        " previous_reading_id, current_reading_id, revises_bill_id, version"
        " ON bills FOR EACH ROW EXECUTE FUNCTION eleconsulit_check_bill_references()"
    )
    op.execute(
        "CREATE TRIGGER bill_frozen_after_draft BEFORE UPDATE ON bills"
        " FOR EACH ROW EXECUTE FUNCTION eleconsulit_freeze_issued_bill()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER bill_frozen_after_draft ON bills")
    op.execute("DROP TRIGGER bill_references_match ON bills")
    op.execute("DROP TRIGGER reading_device_on_submeter ON meter_readings")
    op.execute("DROP TRIGGER audit_logs_append_only ON audit_logs")
    for table in MUTABLE_TABLES:
        op.execute(f"DROP TRIGGER touch_updated_at ON {table}")
    for name in FUNCTIONS:
        op.execute(f"DROP FUNCTION eleconsulit_{name}()")

    op.execute("ALTER TABLE utility_rates DROP CONSTRAINT ex_utility_rates_no_overlap")
    op.execute("ALTER TABLE tenant_assignments DROP CONSTRAINT ex_tenant_assignments_no_overlap")
    # btree_gist is left installed: other objects may use it.

    for table, name, _ in reversed(CHECKS):
        op.drop_constraint(_ck(table, name), table, type_="check")

    op.drop_constraint(op.f("uq_meter_readings_device_id"), "meter_readings", type_="unique")
    op.drop_index("uq_users_email_lower", table_name="users")

    op.drop_column("meter_readings", "nonce")
    op.drop_column("meter_readings", "image_sha256")
    op.drop_column("devices", "last_nonce")
    for table in MUTABLE_TABLES:
        op.drop_column(table, "updated_at")
