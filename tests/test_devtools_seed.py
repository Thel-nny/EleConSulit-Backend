from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.devtools.seed import _demo_property
from app.models import Device, MeterType, Property, Room, Role, Submeter
from tests.conftest import make_user


def test_seed_adds_device_to_existing_demo_submeter_once(db):
    landlord = make_user(db, "seed-landlord@test.local", Role.LANDLORD)
    tenant = make_user(db, "seed-tenant@test.local", Role.TENANT)
    property = Property(
        landlord_id=landlord.user_id,
        name="Demo Boarding House",
        address="Iloilo City",
    )
    room = Room(property=property, name="Room 1")
    submeter = Submeter(
        room=room,
        meter_type=MeterType.DIGITAL_WHEEL,
        num_digits=5,
        decimal_places=1,
        max_load_kw=Decimal("3.00"),
        initial_reading_kwh=Decimal("1000.000"),
        initial_reading_date=date(2026, 1, 1),
    )
    db.add_all([property, room, submeter])
    db.commit()

    _demo_property(db, landlord, tenant)
    _demo_property(db, landlord, tenant)

    devices = list(db.scalars(select(Device)))
    assert len(devices) == 1
    assert devices[0].submeter_id == submeter.submeter_id
