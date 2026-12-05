"""Database rules the manuscript depends on, enforced by constraints (not just code)."""

import hashlib
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillStatus,
    Device,
    MeterReading,
    MeterType,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
    TenantAssignment,
    UtilityRate,
)
from tests.conftest import make_user


@pytest.fixture
def setup(db):
    landlord = make_user(db, "l@test.local", Role.LANDLORD)
    tenant = make_user(db, "t@test.local", Role.TENANT)
    prop = Property(landlord_id=landlord.user_id, name="P", address="Iloilo")
    room = Room(property=prop, name="R1")
    submeter = Submeter(
        room=room,
        meter_type=MeterType.STATIC_DISPLAY,
        num_digits=6,
        max_load_kw=Decimal("3"),
        initial_reading_kwh=Decimal("100"),
        initial_reading_date=date(2026, 11, 1),
    )
    db.add_all([prop, room, submeter])
    db.flush()
    assignment = TenantAssignment(tenant_id=tenant.user_id, room_id=room.room_id, start_date=date(2026, 11, 1))
    period = BillingPeriod(property_id=prop.property_id, start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))
    reading = MeterReading(
        submeter_id=submeter.submeter_id,
        source=ReadingSource.DEVICE,
        reading_kwh=Decimal("180"),
        status=ReadingStatus.ACCEPTED,
        captured_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
    )
    db.add_all([assignment, period, reading])
    db.commit()
    return dict(landlord=landlord, assignment=assignment, period=period, reading=reading, submeter=submeter)


def make_bill(setup, version=1, revises=None) -> Bill:
    return Bill(
        assignment_id=setup["assignment"].assignment_id,
        billing_period_id=setup["period"].billing_period_id,
        version=version,
        revises_bill_id=revises,
        current_reading_id=setup["reading"].reading_id,
        previous_reading_kwh=Decimal("100"),
        current_reading_kwh=Decimal("180"),
        total_kwh=Decimal("80"),
        rate_per_kwh=Decimal("14.2537"),
        electricity_charge=Decimal("1140.30"),
        total_amount=Decimal("1140.30"),
    )


def test_same_bill_cannot_be_created_twice(db, setup):
    db.add(make_bill(setup))
    db.commit()
    db.add(make_bill(setup))  # e.g. the cutoff job running twice (R3.7.44)
    with pytest.raises(IntegrityError):
        db.commit()


def test_bill_revision_keeps_the_old_version(db, setup):
    original = make_bill(setup)
    db.add(original)
    db.commit()
    original.status = BillStatus.SUPERSEDED
    revised = make_bill(setup, version=2, revises=original.bill_id)
    db.add(revised)
    db.commit()
    assert db.get(Bill, original.bill_id) is not None  # never overwritten (R3.7.56)
    assert revised.revises_bill_id == original.bill_id


def test_rate_keeps_four_decimals(db, setup):
    rate = UtilityRate(
        provider="MORE Power",
        rate_per_kwh=Decimal("14.2537"),
        effective_from=date(2026, 12, 1),
        updated_by=setup["landlord"].user_id,
    )
    db.add(rate)
    db.commit()
    db.expire_all()
    assert db.get(UtilityRate, rate.rate_id).rate_per_kwh == Decimal("14.2537")


def test_audit_log_stores_old_and_new_values(db, setup):
    entry = AuditLog(
        user_id=setup["landlord"].user_id,
        action="reading.corrected",
        entity_type="meter_reading",
        entity_id=setup["reading"].reading_id,
        old_value={"reading_kwh": "1203.5"},
        new_value={"reading_kwh": "1230.5"},
        reason="OCR misread the third digit",
    )
    db.add(entry)
    db.commit()
    db.expire_all()
    saved = db.get(AuditLog, entry.log_id)
    assert saved.old_value == {"reading_kwh": "1203.5"}
    assert saved.new_value == {"reading_kwh": "1230.5"}


def test_device_id_survives_key_rotation(db, setup):
    device = Device(
        serial_number="ESP-0001",
        submeter_id=setup["submeter"].submeter_id,
        device_key_hash=hashlib.sha256(b"old-key").hexdigest(),
    )
    db.add(device)
    db.commit()
    device_id = device.device_id

    device.key_revoked_at = datetime.now(timezone.utc)
    device.device_key_hash = hashlib.sha256(b"new-key").hexdigest()
    db.commit()
    assert db.get(Device, device_id).device_key_hash == hashlib.sha256(b"new-key").hexdigest()


def test_one_device_per_submeter(db, setup):
    for n in (1, 2):
        db.add(
            Device(
                serial_number=f"ESP-{n}",
                submeter_id=setup["submeter"].submeter_id,
                device_key_hash=uuid.uuid4().hex * 2,
            )
        )
    with pytest.raises(IntegrityError):
        db.commit()
