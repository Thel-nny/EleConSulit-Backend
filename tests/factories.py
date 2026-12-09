"""Small builders for rows the schema and ingestion tests need. They flush, not commit."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models import Device, MeterType, Property, Room, Submeter, User


def make_room(db: Session, landlord: User, name: str = "R1") -> Room:
    """A property with one room and its submeter."""
    prop = Property(landlord_id=landlord.user_id, name=f"{name} House", address="Iloilo City")
    room = Room(property=prop, name=name)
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
    return room


def make_device(db: Session, submeter: Submeter | None, key: str, serial: str = "ESP-0001") -> Device:
    device = Device(
        serial_number=serial,
        submeter_id=None if submeter is None else submeter.submeter_id,
        device_key_hash=hashlib.sha256(key.encode()).hexdigest(),
    )
    db.add(device)
    db.flush()
    return device
