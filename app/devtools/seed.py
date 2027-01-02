"""Create the admin account (and demo data in development).

Run from the backend root:  python -m app.devtools.seed
Safe to run more than once: existing demo data is reused and the sample bill is not duplicated.
"""

import hashlib
import secrets
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import get_now, manila_today
from app.core.config import settings
from app.core.security import hash_password
from app.db import SessionLocal
from app.models import (
    Device,
    Bill,
    BillStatus,
    BillingPeriod,
    BillingPeriodStatus,
    Forecast,
    ForecastStatus,
    MeterReading,
    MeterType,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
    TenantAssignment,
    User,
)

# Demo data exists ONLY when ENVIRONMENT=development. Never in pilot/production.
DEMO_USERS = [
    ("landlord@demo.local", "Demo", "Landlord", Role.LANDLORD),
    ("tenant@demo.local", "Demo", "Tenant", Role.TENANT),
]
DEMO_PASSWORD = "demo12345"
DEMO_PROPERTY = "Demo Boarding House"
DEMO_DEVICE_SERIAL = "ESP-DEMO-001"


def _ensure(db: Session, email: str, first: str, last: str, role: Role, password: str) -> User:
    email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user:
        print(f"exists   {email}")
        return user
    user = User(
        email=email,
        password_hash=hash_password(password),
        first_name=first,
        last_name=last,
        role=role,
        # Seeded accounts never receive a code email, so they start verified.
        email_verified_at=get_now(),
    )
    db.add(user)
    db.flush()
    print(f"created  {email} ({role.value})")
    return user


def _ensure_demo_device(db: Session, submeter: Submeter) -> Device:
    device = db.scalar(select(Device).where(Device.submeter_id == submeter.submeter_id))
    if device is not None:
        print(f"exists   demo device {device.serial_number} ({device.device_id})")
        return device

    device = db.scalar(select(Device).where(Device.serial_number == DEMO_DEVICE_SERIAL))
    if device is not None:
        raise RuntimeError(
            f"{DEMO_DEVICE_SERIAL} already exists but is not paired with the demo submeter"
        )

    device = Device(
        submeter_id=submeter.submeter_id,
        serial_number=DEMO_DEVICE_SERIAL,
        device_key_hash=hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
    )
    db.add(device)
    db.flush()
    print(f"created  demo device {device.serial_number} ({device.device_id})")
    return device


def _demo_property(db: Session, landlord: User, tenant: User) -> None:
    prop = db.scalar(
        select(Property).where(
            Property.landlord_id == landlord.user_id,
            Property.name == DEMO_PROPERTY,
        )
    )
    if prop is not None:
        print(f"exists   {DEMO_PROPERTY}")
        submeter = db.scalar(
            select(Submeter)
            .join(Room, Room.room_id == Submeter.room_id)
            .where(Room.property_id == prop.property_id, Room.name == "Room 1")
        )
        if submeter is None:
            raise RuntimeError(f"{DEMO_PROPERTY} has no submeter for Room 1")
        _ensure_demo_device(db, submeter)
        return

    now = get_now()
    today = manila_today(now)
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)

    prop = db.scalar(
        select(Property).where(Property.landlord_id == landlord.user_id, Property.name == DEMO_PROPERTY)
    )
    if prop is None:
        prop = Property(
            landlord_id=landlord.user_id,
            name=DEMO_PROPERTY,
            address="Jaro, Iloilo City",
            cutoff_day=25,
            latitude=Decimal("10.720000"),
            longitude=Decimal("122.562100"),
        )
        room = Room(property=prop, name="Room 1")
        submeter = Submeter(
            room=room,
            meter_type=MeterType.DIGITAL_WHEEL,
            num_digits=5,
            decimal_places=1,
            max_load_kw=Decimal("3.00"),
            initial_reading_kwh=Decimal("1000.000"),
            initial_reading_date=month_start,
        )
        db.add_all([prop, room, submeter])
        db.flush()
    _ensure_demo_device(db, submeter)
        db.add(TenantAssignment(tenant_id=tenant.user_id, room_id=room.room_id, start_date=month_start))

        # One accepted reading per day this month, about 4 kWh/day, plus one just now.
        kwh = Decimal("1000.000")
        for days_ago in range((today - month_start).days, 0, -1):
            kwh += Decimal("4.2")
            db.add(
                MeterReading(
                    submeter_id=submeter.submeter_id,
                    source=ReadingSource.DEVICE,
                    reading_kwh=kwh,
                    ocr_confidence=Decimal("92.5"),
                    status=ReadingStatus.ACCEPTED,
                    captured_at=now - timedelta(days=days_ago),
                )
            )
        db.add(
            MeterReading(
                submeter_id=submeter.submeter_id,
                source=ReadingSource.DEVICE,
                reading_kwh=kwh + Decimal("1.8"),
                ocr_confidence=Decimal("90.1"),
                status=ReadingStatus.ACCEPTED,
                captured_at=now - timedelta(minutes=15),
            )
        )

        db.add(
            Forecast(
                submeter_id=submeter.submeter_id,
                period_start=month_start,
                period_end=next_month - timedelta(days=1),
                status=ForecastStatus.READY,
                consumption_to_date_kwh=kwh + Decimal("1.8") - Decimal("1000.000"),
                projected_cost_mean=Decimal("1450.00"),
                projected_cost_low=Decimal("1320.00"),
                projected_cost_high=Decimal("1580.00"),
            )
        )
        print(f"created  {DEMO_PROPERTY} (Room 1, submeter, readings, forecast)")
    else:
        print(f"exists   {DEMO_PROPERTY}")
        room = db.scalar(select(Room).where(Room.property_id == prop.property_id, Room.name == "Room 1"))
        if room is None:
            raise RuntimeError(f"{DEMO_PROPERTY} exists but Room 1 is missing")
        submeter = db.scalar(select(Submeter).where(Submeter.room_id == room.room_id))
        if submeter is None:
            raise RuntimeError(f"{DEMO_PROPERTY} Room 1 exists but its submeter is missing")
        db.flush()
        assignment = db.scalar(
            select(TenantAssignment).where(
                TenantAssignment.tenant_id == tenant.user_id,
                TenantAssignment.room_id == room.room_id,
            )
        )
        if assignment is None:
            assignment = TenantAssignment(
                tenant_id=tenant.user_id,
                room_id=room.room_id,
                start_date=month_start,
            )
            db.add(assignment)
            db.flush()

    assignment = db.scalar(
        select(TenantAssignment).where(
            TenantAssignment.tenant_id == tenant.user_id,
            TenantAssignment.room_id == room.room_id,
        )
    )
    assert assignment is not None

    period = db.scalar(
        select(BillingPeriod).where(
            BillingPeriod.property_id == prop.property_id,
            BillingPeriod.start_date == month_start,
        )
    )
    if period is None:
        period = BillingPeriod(
            property_id=prop.property_id,
            start_date=month_start,
            end_date=next_month - timedelta(days=1),
            status=BillingPeriodStatus.BILLED,
        )
        db.add(period)
        db.flush()

    existing_bill = db.scalar(
        select(Bill).where(
            Bill.assignment_id == assignment.assignment_id,
            Bill.billing_period_id == period.billing_period_id,
            Bill.version == 1,
        )
    )
    if existing_bill is not None:
        print(f"exists   demo bill {existing_bill.bill_id}")
        return

    readings = list(
        db.scalars(
            select(MeterReading)
            .where(
                MeterReading.submeter_id == submeter.submeter_id,
                MeterReading.status == ReadingStatus.ACCEPTED,
                MeterReading.reading_kwh.is_not(None),
            )
            .order_by(MeterReading.captured_at.desc())
            .limit(2)
        )
    )
    if not readings:
        raise RuntimeError(f"{DEMO_PROPERTY} has no accepted reading to use for its sample bill")
    current_reading = readings[0]
    previous_reading = readings[1] if len(readings) > 1 else None
    previous_kwh = previous_reading.reading_kwh if previous_reading else submeter.initial_reading_kwh
    assert current_reading.reading_kwh is not None and previous_kwh is not None
    total_kwh = max(current_reading.reading_kwh - previous_kwh, Decimal("0.000"))
    rate_per_kwh = Decimal("12.5000")
    charge = (total_kwh * rate_per_kwh).quantize(Decimal("0.01"))
    db.add(
        Bill(
            assignment_id=assignment.assignment_id,
            billing_period_id=period.billing_period_id,
            version=1,
            previous_reading_id=previous_reading.reading_id if previous_reading else None,
            current_reading_id=current_reading.reading_id,
            previous_reading_kwh=previous_kwh,
            current_reading_kwh=current_reading.reading_kwh,
            total_kwh=total_kwh,
            rate_per_kwh=rate_per_kwh,
            electricity_charge=charge,
            total_amount=charge,
            status=BillStatus.SENT,
            due_date=today + timedelta(days=7),
            sent_at=now,
        )
    )
    print(f"created  demo SENT bill for {DEMO_PROPERTY}")


def main() -> None:
    with SessionLocal() as db:
        _ensure(db, settings.admin_email, "System", "Admin", Role.ADMIN, settings.admin_password)
        if settings.environment == "development":
            users = {role: _ensure(db, e, f, l, role, DEMO_PASSWORD) for e, f, l, role in DEMO_USERS}
            _demo_property(db, users[Role.LANDLORD], users[Role.TENANT])
        db.commit()


if __name__ == "__main__":
    main()
