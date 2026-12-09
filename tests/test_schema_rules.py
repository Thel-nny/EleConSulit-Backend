"""CAP-80: data rules enforced by the database, the parts that also hold on SQLite.

Rules that need Postgres (overlapping stays, triggers, hex formats, rounding) are
in test_postgres_schema.py.
"""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import (
    Bill,
    BillingPeriod,
    Device,
    Forecast,
    ForecastStatus,
    MeterReading,
    ReadingSource,
    ReadingStatus,
    Role,
    TenantAssignment,
    User,
    UtilityRate,
)
from tests.conftest import make_user
from tests.factories import make_device, make_room

AT = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)


@pytest.fixture
def room(db):
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    room = make_room(db, landlord)
    db.commit()
    return room


def reading(room, **overrides) -> MeterReading:
    values = dict(
        submeter_id=room.submeter.submeter_id,
        source=ReadingSource.DEVICE,
        status=ReadingStatus.PENDING,
        captured_at=AT,
    )
    values.update(overrides)
    return MeterReading(**values)


def assert_rejected(db, *rows):
    db.add_all(rows)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------------------------------------------------------------- users


def test_email_is_unique_ignoring_case(db):
    make_user(db, "ana@test.local", Role.TENANT)
    with pytest.raises(IntegrityError):
        make_user(db, "Ana@Test.Local", Role.TENANT)


def test_invalid_role_is_rejected(db):
    db.add(User(email="x@test.local", password_hash="h", first_name="X", last_name="Y", role=Role.TENANT))
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(User.__table__.update().values(role="SUPERUSER"))  # bypasses the Python enum


def test_updated_at_moves_when_a_row_changes(db):
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    user = User(
        email="u@test.local", password_hash="h", first_name="A", last_name="B",
        role=Role.TENANT, updated_at=old,
    )
    db.add(user)
    db.commit()
    user.first_name = "Changed"
    db.commit()
    db.refresh(user)
    assert user.updated_at.replace(tzinfo=timezone.utc) > old


# ---------------------------------------------------------------- tenancies


def test_stay_cannot_end_before_it_starts(db, room):
    tenant = make_user(db, "t@test.local", Role.TENANT)
    assert_rejected(
        db,
        TenantAssignment(
            tenant_id=tenant.user_id, room_id=room.room_id,
            start_date=date(2026, 12, 2), end_date=date(2026, 12, 1),
        ),
    )


def test_one_day_stay_is_allowed(db, room):
    tenant = make_user(db, "t@test.local", Role.TENANT)
    db.add(
        TenantAssignment(
            tenant_id=tenant.user_id, room_id=room.room_id,
            start_date=date(2026, 12, 1), end_date=date(2026, 12, 1),
        )
    )
    db.commit()


# ---------------------------------------------------------------- readings


def test_pending_reading_can_wait_for_ocr_without_kwh(db, room):
    db.add(reading(room, reading_kwh=None))
    db.commit()


def test_accepted_reading_must_have_kwh(db, room):
    assert_rejected(db, reading(room, status=ReadingStatus.ACCEPTED, reading_kwh=None))


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_flagged_reading_must_say_why(db, room, reason):
    assert_rejected(db, reading(room, status=ReadingStatus.FLAGGED, flag_reason=reason))


@pytest.mark.parametrize(
    "overrides",
    [
        {"reading_kwh": Decimal("-0.001")},
        {"ocr_confidence": Decimal("100.01")},
        {"ocr_confidence": Decimal("-1")},
        {"nonce": 0},
        {"image_sha256": "abc123"},
    ],
    ids=["negative-kwh", "confidence-over-100", "negative-confidence", "zero-nonce", "short-digest"],
)
def test_reading_values_out_of_range_are_rejected(db, room, overrides):
    assert_rejected(db, reading(room, **overrides))


def test_device_cannot_reuse_a_nonce(db, room):
    device = make_device(db, room.submeter, key="k1")
    db.add(reading(room, device_id=device.device_id, nonce=7, captured_at=AT))
    db.commit()
    assert_rejected(
        db, reading(room, device_id=device.device_id, nonce=7, captured_at=datetime(2026, 12, 5, 3, tzinfo=timezone.utc))
    )


def test_device_key_hash_must_be_a_sha256(db, room):
    assert_rejected(db, Device(serial_number="ESP-X", device_key_hash="not-a-hash"))


# ---------------------------------------------------------------- money


def _bill_world(db, room):
    tenant = make_user(db, "t@test.local", Role.TENANT)
    assignment = TenantAssignment(tenant_id=tenant.user_id, room_id=room.room_id, start_date=date(2026, 11, 1))
    period = BillingPeriod(property_id=room.property_id, start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))
    current = reading(room, status=ReadingStatus.ACCEPTED, reading_kwh=Decimal("180"))
    db.add_all([assignment, period, current])
    db.commit()
    return assignment, period, current


def bill(assignment, period, current, **overrides) -> Bill:
    values = dict(
        assignment_id=assignment.assignment_id,
        billing_period_id=period.billing_period_id,
        current_reading_id=current.reading_id,
        previous_reading_kwh=Decimal("100"),
        current_reading_kwh=Decimal("180"),
        total_kwh=Decimal("80"),
        rate_per_kwh=Decimal("14.2537"),
        electricity_charge=Decimal("1140.30"),
        total_amount=Decimal("1140.30"),
    )
    values.update(overrides)
    return Bill(**values)


@pytest.mark.parametrize(
    "field", ["total_kwh", "rate_per_kwh", "electricity_charge", "total_amount", "current_reading_kwh"]
)
def test_bill_amounts_cannot_be_negative(db, room, field):
    assert_rejected(db, bill(*_bill_world(db, room), **{field: Decimal("-1")}))


def test_bill_revision_must_point_at_the_bill_it_replaces(db, room):
    assert_rejected(db, bill(*_bill_world(db, room), version=2, revises_bill_id=None))


def test_billing_period_cannot_end_before_it_starts(db, room):
    assert_rejected(
        db, BillingPeriod(property_id=room.property_id, start_date=date(2026, 12, 1), end_date=date(2026, 11, 30))
    )


def test_negative_main_bill_is_rejected(db, room):
    assert_rejected(
        db,
        BillingPeriod(
            property_id=room.property_id, start_date=date(2026, 12, 1), end_date=date(2026, 12, 31),
            main_bill_amount=Decimal("-5"),
        ),
    )


def test_negative_utility_rate_is_rejected(db):
    admin = make_user(db, "admin@test.local", Role.ADMIN)
    assert_rejected(
        db,
        UtilityRate(
            provider="MORE Power", rate_per_kwh=Decimal("-0.01"),
            effective_from=date(2026, 12, 1), updated_by=admin.user_id,
        ),
    )


# ---------------------------------------------------------------- forecasts


def forecast(room, **overrides) -> Forecast:
    values = dict(
        submeter_id=room.submeter.submeter_id,
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
        status=ForecastStatus.READY,
        projected_cost_low=Decimal("900"),
        projected_cost_mean=Decimal("1000"),
        projected_cost_high=Decimal("1100"),
    )
    values.update(overrides)
    return Forecast(**values)


def test_ready_forecast_must_be_a_full_range(db, room):
    assert_rejected(db, forecast(room, projected_cost_high=None))


def test_forecast_range_must_be_in_order(db, room):
    assert_rejected(db, forecast(room, projected_cost_low=Decimal("1050")))


def test_insufficient_data_forecast_has_no_amounts(db, room):
    db.add(
        forecast(
            room, status=ForecastStatus.INSUFFICIENT_DATA,
            projected_cost_low=None, projected_cost_mean=None, projected_cost_high=None,
        )
    )
    db.commit()
