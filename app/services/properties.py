"""Saving a landlord's properties, rooms and submeters.

Ownership: every lookup here filters on Property.landlord_id == the signed-in user,
in the query itself. Another landlord's property (or a room in it) is reported as
404, like everywhere else (see app/services/access.py), so ids in other people's
properties can't be discovered. Rooms are only ever looked up THROUGH their
property, so a room id from someone else's property never matches.
"""

import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import MeterReading, Property, Room, Submeter, User
from app.schemas.properties import PropertyDetail, RoomOut, SubmeterIn, SubmeterOut

# Fields that bills and reading validation depend on. Once a submeter has readings
# they can't change, or old readings and bills would stop adding up.
LOCKED_AFTER_READINGS = ("num_digits", "decimal_places", "initial_reading_kwh", "initial_reading_date")


def get_property_for_landlord(db: Session, user: User, property_id: uuid.UUID) -> Property:
    prop = db.scalar(
        select(Property).where(Property.property_id == property_id, Property.landlord_id == user.user_id)
    )
    if prop is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Property not found")
    return prop


def get_room_in_property(db: Session, prop: Property, room_id: uuid.UUID) -> Room:
    room = db.scalar(select(Room).where(Room.room_id == room_id, Room.property_id == prop.property_id))
    if room is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Room not found")
    return room


def ensure_room_name_free(db: Session, prop: Property, name: str, except_room: Room | None = None) -> None:
    """Room names are unique within a property (case ignored, so "A1" and "a1" clash)."""
    stmt = select(Room.room_id).where(
        Room.property_id == prop.property_id, func.lower(Room.name) == name.lower()
    )
    if except_room is not None:
        stmt = stmt.where(Room.room_id != except_room.room_id)
    if db.scalar(stmt) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This property already has a room named “{name}”")


def submeters_with_readings(db: Session, submeter_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not submeter_ids:
        return set()
    rows = db.scalars(
        select(MeterReading.submeter_id).where(MeterReading.submeter_id.in_(submeter_ids)).distinct()
    )
    return set(rows)


def save_submeter(db: Session, room: Room, body: SubmeterIn) -> Submeter:
    """Adds the room's submeter, or updates it. A room has at most one submeter."""
    values = body.model_dump()
    submeter = room.submeter
    if submeter is None:
        submeter = Submeter(room=room, **values)
        db.add(submeter)
        return submeter

    if submeters_with_readings(db, [submeter.submeter_id]):
        changed = [f for f in LOCKED_AFTER_READINGS if getattr(submeter, f) != values[f]]
        if changed:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This submeter already has readings, so its digits and starting reading can't change. "
                "Only the serial number, meter type and maximum load can be edited.",
            )
    for field, value in values.items():
        setattr(submeter, field, value)
    return submeter


def _submeter_out(submeter: Submeter, has_readings: bool) -> SubmeterOut:
    return SubmeterOut(
        id=submeter.submeter_id,
        serial_number=submeter.serial_number,
        meter_type=submeter.meter_type,
        num_digits=submeter.num_digits,
        decimal_places=submeter.decimal_places,
        max_load_kw=submeter.max_load_kw,
        initial_reading_kwh=submeter.initial_reading_kwh,
        initial_reading_date=submeter.initial_reading_date,
        has_readings=has_readings,
    )


def room_out(db: Session, room: Room, with_readings: set[uuid.UUID] | None = None) -> RoomOut:
    submeter = room.submeter
    if submeter is not None and with_readings is None:
        with_readings = submeters_with_readings(db, [submeter.submeter_id])
    return RoomOut(
        id=room.room_id,
        property_id=room.property_id,
        name=room.name,
        submeter=_submeter_out(submeter, submeter.submeter_id in (with_readings or set())) if submeter else None,
    )


def property_detail(db: Session, prop: Property) -> PropertyDetail:
    rooms = list(db.scalars(select(Room).where(Room.property_id == prop.property_id).order_by(Room.name)))
    with_readings = submeters_with_readings(db, [r.submeter.submeter_id for r in rooms if r.submeter])
    return PropertyDetail(
        id=prop.property_id,
        name=prop.name,
        address=prop.address,
        contact_number=prop.contact_number,
        utility_provider=prop.utility_provider,
        cutoff_day=prop.cutoff_day,
        latitude=prop.latitude,
        longitude=prop.longitude,
        rooms=[room_out(db, r, with_readings) for r in rooms],
    )
