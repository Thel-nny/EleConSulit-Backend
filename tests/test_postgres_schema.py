"""CAP-80: the migrations on real Postgres, and the rules SQLite cannot check.

Skipped unless TEST_POSTGRES_URL is set. It must point at a throwaway database
whose name contains "test": the public schema is DROPPED and rebuilt from the
migrations. For example:

    docker run -d --rm --name eleconsulit-test-db -e POSTGRES_PASSWORD=test \\
        -e POSTGRES_DB=eleconsulit_test -p 55432:5432 postgres:16-alpine
    TEST_POSTGRES_URL=postgresql+psycopg://postgres:test@localhost:55432/eleconsulit_test pytest

A Neon branch made for testing works too.
"""

import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, make_url, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillStatus,
    MeterReading,
    ReadingSource,
    ReadingStatus,
    Role,
    TenantAssignment,
    User,
    UtilityRate,
)
from app.services.ingestion import DeviceUpload, record_device_reading, sha256_hex
from tests.conftest import make_user
from tests.factories import make_device, make_room

URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL not set")

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)

TABLES = {
    "users", "properties", "rooms", "submeters", "tenant_assignments", "devices",
    "meter_readings", "forecasts", "billing_periods", "bills", "utility_rates", "audit_logs",
}
MUTABLE = TABLES - {"audit_logs"}


def _alembic() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", URL.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def engine():
    if "test" not in (make_url(URL).database or ""):
        pytest.fail("TEST_POSTGRES_URL must name a throwaway database with 'test' in its name")
    engine = create_engine(URL)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP SCHEMA public CASCADE")
        conn.exec_driver_sql("CREATE SCHEMA public")
    cfg = _alembic()
    # Fresh database -> head, then prove this migration can be undone and redone.
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "-1")
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine):
    """A session whose work is all rolled back after the test.

    session.commit() releases a savepoint; session.rollback() goes back to the last
    commit, so a test can commit its setup, then expect a statement to fail.
    """
    with engine.connect() as conn:
        outer = conn.begin()
        session = Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
        yield session
        session.close()
        outer.rollback()


def rejected(db, *rows, match: str | None = None):
    db.add_all(rows)
    with pytest.raises(DBAPIError, match=match):
        db.flush()
    db.rollback()


def sql_rejected(db, statement: str, match: str | None = None, **params):
    with pytest.raises(DBAPIError, match=match):
        db.execute(text(statement), params)
    db.rollback()


@pytest.fixture
def world(db):
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    other_landlord = make_user(db, "other@test.local", Role.LANDLORD)
    tenant = make_user(db, "tenant@test.local", Role.TENANT)
    room = make_room(db, landlord, "A1")
    other_room = make_room(db, other_landlord, "B1")
    db.commit()
    return dict(landlord=landlord, tenant=tenant, room=room, other_room=other_room)


# ---------------------------------------------------------------- migration


def test_migration_creates_tables_triggers_and_exclusions(db):
    tables = set(db.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
    assert TABLES <= tables

    triggers = set(
        db.execute(
            text(
                "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
                " WHERE NOT t.tgisinternal"
            )
        ).tuples()
    )
    assert {(t, "touch_updated_at") for t in MUTABLE} <= triggers
    assert {
        ("audit_logs", "audit_logs_append_only"),
        ("meter_readings", "reading_device_on_submeter"),
        ("bills", "bill_references_match"),
        ("bills", "bill_frozen_after_draft"),
    } <= triggers

    exclusions = set(db.scalars(text("SELECT conname FROM pg_constraint WHERE contype = 'x'")))
    assert {"ex_tenant_assignments_no_overlap", "ex_utility_rates_no_overlap"} <= exclusions

    no_updated_at = set(
        db.scalars(
            text(
                "SELECT table_name FROM information_schema.tables t WHERE table_schema = 'public'"
                " AND table_name = ANY(:names) AND NOT EXISTS (SELECT 1 FROM information_schema.columns c"
                " WHERE c.table_name = t.table_name AND c.column_name = 'updated_at')"
            ),
            {"names": list(MUTABLE)},
        )
    )
    assert no_updated_at == set()


# ---------------------------------------------------------------- users


def test_email_is_unique_ignoring_case(db, world):
    sql_rejected(
        db,
        "INSERT INTO users (user_id, email, password_hash, first_name, last_name, role)"
        " VALUES (gen_random_uuid(), 'LANDLORD@test.local', 'h', 'A', 'B', 'TENANT')",
        match="uq_users_email_lower",
    )


def test_invalid_role_is_rejected(db, world):
    sql_rejected(db, "UPDATE users SET role = 'SUPERUSER'", match="user_role")


# ---------------------------------------------------------------- tenancies


def stay(world, start, end=None, room="room"):
    return TenantAssignment(
        tenant_id=world["tenant"].user_id, room_id=world[room].room_id, start_date=start, end_date=end
    )


def test_overlapping_stays_in_one_room_are_rejected(db, world):
    db.add(stay(world, date(2026, 1, 1), date(2026, 1, 31)))
    db.commit()
    rejected(db, stay(world, date(2026, 1, 31), date(2026, 2, 28)), match="ex_tenant_assignments_no_overlap")


def test_open_ended_stay_blocks_any_later_stay(db, world):
    db.add(stay(world, date(2026, 1, 1)))
    db.commit()
    rejected(db, stay(world, date(2027, 6, 1)), match="ex_tenant_assignments_no_overlap")


def test_back_to_back_stays_are_allowed(db, world):
    db.add(stay(world, date(2026, 1, 1), date(2026, 1, 31)))
    db.add(stay(world, date(2026, 2, 1)))
    db.commit()


def test_same_dates_in_different_rooms_are_allowed(db, world):
    db.add(stay(world, date(2026, 1, 1)))
    db.add(stay(world, date(2026, 1, 1), room="other_room"))
    db.commit()


# ---------------------------------------------------------------- rates


def rate(world, start, end=None, provider="MORE Power"):
    return UtilityRate(
        provider=provider, rate_per_kwh=Decimal("14.2537"), effective_from=start, effective_to=end,
        updated_by=world["landlord"].user_id,
    )


def test_overlapping_rates_for_one_provider_are_rejected(db, world):
    db.add(rate(world, date(2026, 1, 1)))
    db.commit()
    rejected(db, rate(world, date(2026, 6, 1)), match="ex_utility_rates_no_overlap")


def test_consecutive_rates_and_other_providers_are_allowed(db, world):
    db.add_all([
        rate(world, date(2026, 1, 1), date(2026, 5, 31)),
        rate(world, date(2026, 6, 1)),
        rate(world, date(2026, 1, 1), provider="Other Co"),
    ])
    db.commit()


# ---------------------------------------------------------------- formats


def test_device_key_hash_must_be_lowercase_hex(db, world):
    sql_rejected(
        db,
        "INSERT INTO devices (device_id, serial_number, device_key_hash)"
        " VALUES (gen_random_uuid(), 'ESP-UP', :h)",
        h="A" * 64,
        match="ck_devices_key_hash_hex",
    )


def test_image_digest_must_be_lowercase_hex(db, world):
    rejected(
        db,
        MeterReading(
            submeter_id=world["room"].submeter.submeter_id, source=ReadingSource.FALLBACK_PHOTO,
            captured_at=NOW, image_sha256="Z" * 64,
        ),
        match="ck_meter_readings_image_sha256_hex",
    )


# ---------------------------------------------------------------- readings


def test_reading_from_a_device_on_another_submeter_is_rejected(db, world):
    device = make_device(db, world["other_room"].submeter, key="k")
    db.commit()
    rejected(
        db,
        MeterReading(
            submeter_id=world["room"].submeter.submeter_id, device_id=device.device_id,
            source=ReadingSource.DEVICE, captured_at=NOW, nonce=1,
        ),
        match="is not on submeter",
    )


def test_accepted_reading_without_kwh_is_rejected(db, world):
    rejected(
        db,
        MeterReading(
            submeter_id=world["room"].submeter.submeter_id, source=ReadingSource.DEVICE,
            status=ReadingStatus.ACCEPTED, captured_at=NOW,
        ),
        match="ck_meter_readings_accepted_has_kwh",
    )


# ---------------------------------------------------------------- bills


@pytest.fixture
def billing(db, world):
    room, other = world["room"], world["other_room"]
    assignment = stay(world, date(2026, 11, 1))
    period = BillingPeriod(property_id=room.property_id, start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))
    foreign_period = BillingPeriod(
        property_id=other.property_id, start_date=date(2026, 11, 1), end_date=date(2026, 11, 30)
    )

    def accepted(r, kwh, status=ReadingStatus.ACCEPTED):
        return MeterReading(
            submeter_id=r.submeter.submeter_id, source=ReadingSource.MANUAL, status=status,
            reading_kwh=Decimal(kwh), captured_at=NOW,
            flag_reason="check" if status == ReadingStatus.FLAGGED else None,
        )

    current = accepted(room, "180")
    foreign_reading = accepted(other, "50")
    db.add_all([assignment, period, foreign_period, current, foreign_reading])
    db.commit()
    flagged = accepted(room, "999", ReadingStatus.FLAGGED)
    flagged.captured_at = NOW + timedelta(hours=1)
    db.add(flagged)
    db.commit()
    return dict(
        assignment=assignment, period=period, foreign_period=foreign_period, current=current,
        foreign_reading=foreign_reading, flagged=flagged,
    )


def bill(b, **overrides) -> Bill:
    values = dict(
        assignment_id=b["assignment"].assignment_id,
        billing_period_id=b["period"].billing_period_id,
        current_reading_id=b["current"].reading_id,
        previous_reading_kwh=Decimal("100"),
        current_reading_kwh=Decimal("180"),
        total_kwh=Decimal("80"),
        rate_per_kwh=Decimal("14.2537"),
        electricity_charge=Decimal("1140.30"),
        total_amount=Decimal("1140.30"),
    )
    values.update(overrides)
    return Bill(**values)


def test_valid_bill_is_accepted(db, billing):
    db.add(bill(billing))
    db.commit()


def test_bill_for_another_propertys_period_is_rejected(db, billing):
    rejected(db, bill(billing, billing_period_id=billing["foreign_period"].billing_period_id), match="another property")


def test_bill_using_another_rooms_reading_is_rejected(db, billing):
    rejected(db, bill(billing, current_reading_id=billing["foreign_reading"].reading_id), match="current reading")


def test_bill_using_an_unaccepted_reading_is_rejected(db, billing):
    rejected(db, bill(billing, previous_reading_id=billing["flagged"].reading_id), match="previous reading")


def test_bill_charge_must_be_rounded_kwh_times_rate(db, billing):
    rejected(db, bill(billing, electricity_charge=Decimal("1140.29")), match="ck_bills_charge_rounding")


def test_revision_of_another_tenants_bill_is_rejected(db, billing, world):
    other_tenant = make_user(db, "other.tenant@test.local", Role.TENANT)
    other_stay = TenantAssignment(
        tenant_id=other_tenant.user_id, room_id=world["room"].room_id,
        start_date=date(2025, 1, 1), end_date=date(2025, 12, 31),
    )
    db.add(other_stay)
    db.commit()
    original = bill(billing, assignment_id=other_stay.assignment_id)
    db.add(original)
    db.commit()
    rejected(db, bill(billing, version=2, revises_bill_id=original.bill_id), match="earlier bill")


def test_sent_bill_amounts_are_frozen(db, billing):
    sent = bill(billing)
    db.add(sent)
    db.commit()
    sent.status = BillStatus.SENT
    db.commit()

    sql_rejected(
        db, "UPDATE bills SET total_amount = total_amount + 1 WHERE bill_id = :id",
        id=sent.bill_id, match="already sent",
    )
    sql_rejected(db, "UPDATE bills SET status = 'DRAFT' WHERE bill_id = :id", id=sent.bill_id, match="already sent")

    db.execute(text("UPDATE bills SET status = 'PAID' WHERE bill_id = :id"), {"id": sent.bill_id})
    db.commit()


# ---------------------------------------------------------------- updated_at and audit


def test_updated_at_is_set_by_the_database_on_raw_updates(db, world):
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    user_id = world["tenant"].user_id
    db.execute(text("UPDATE users SET updated_at = :old WHERE user_id = :id"), {"old": old, "id": user_id})
    db.commit()
    # The trigger overrides even an explicit old value, so it always reflects the change.
    assert db.scalar(select(User.updated_at).where(User.user_id == user_id)) > old
    db.execute(text("UPDATE users SET first_name = 'Changed' WHERE user_id = :id"), {"id": user_id})
    assert db.scalar(select(User.updated_at).where(User.user_id == user_id)) > old


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_logs SET reason = 'edited'", "DELETE FROM audit_logs", "TRUNCATE audit_logs"],
)
def test_audit_log_cannot_be_changed_or_removed(db, world, statement):
    db.add(
        AuditLog(
            user_id=world["landlord"].user_id, action="reading.corrected", entity_type="meter_reading",
            entity_id=world["room"].room_id, reason="test",
        )
    )
    db.commit()
    sql_rejected(db, statement, match="append-only")
    assert db.scalar(select(func.count()).select_from(AuditLog)) == 1


# ---------------------------------------------------------------- concurrent uploads


@pytest.fixture
def committed_device(engine):
    """Rows committed for real, so two connections can see them. Removed afterwards."""
    with Session(engine, expire_on_commit=False) as s:
        landlord = make_user(s, "concurrent@test.local", Role.LANDLORD)
        room = make_room(s, landlord)
        device = make_device(s, room.submeter, key="concurrent-key")
        s.commit()
    yield device
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_append_only")
        conn.exec_driver_sql("TRUNCATE users, properties, rooms, submeters, devices, meter_readings CASCADE")
        conn.exec_driver_sql("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_append_only")


def test_concurrent_identical_uploads_store_one_reading(engine, committed_device):
    image = sha256_hex(b"jpeg")
    up = DeviceUpload(device_key="concurrent-key", nonce=1, captured_at=NOW, image_sha256=image, image_path="r/1.jpg")
    first_holds_lock = threading.Event()
    results, errors, waited = {}, [], {}

    def first():
        try:
            with Session(engine) as s:
                results["first"] = record_device_reading(s, up, NOW)
                first_holds_lock.set()
                time.sleep(0.5)  # keep the device row locked while "second" arrives
                s.commit()
                results["first_id"] = results["first"].reading.reading_id
        except Exception as e:  # pragma: no cover - reported below
            errors.append(e)
            first_holds_lock.set()

    def second():
        try:
            first_holds_lock.wait(5)
            with Session(engine) as s:
                started = time.monotonic()
                results["second"] = record_device_reading(s, up, NOW)
                waited["seconds"] = time.monotonic() - started
                s.commit()
                results["second_id"] = results["second"].reading.reading_id
        except Exception as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert errors == []
    assert results["first"].created and not results["second"].created
    assert results["first_id"] == results["second_id"]
    assert waited["seconds"] >= 0.3  # the second upload waited for the first one's lock
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(MeterReading)) == 1
