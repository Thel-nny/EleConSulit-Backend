"""Who may see which room. Every endpoint that takes a room/unit id goes through here.

Rules:
- ADMIN:    every room.
- LANDLORD: rooms in properties they own.
- TENANT:   rooms they have an active assignment in (today, Manila time).

A room the user may not see is reported as 404, not 403, so a user cannot
discover which ids exist in other landlords' properties.
"""

import uuid
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, or_, select, true
from sqlalchemy.orm import Session

from app.models import Property, Role, Room, TenantAssignment, User


def room_access_filter(user: User, today: date) -> ColumnElement[bool]:
    """A WHERE clause on Room limited to the rooms this user may see."""
    if user.role == Role.ADMIN:
        return true()
    if user.role == Role.LANDLORD:
        owned = select(Property.property_id).where(Property.landlord_id == user.user_id)
        return Room.property_id.in_(owned)
    if user.role == Role.TENANT:
        active = select(TenantAssignment.room_id).where(
            TenantAssignment.tenant_id == user.user_id,
            TenantAssignment.start_date <= today,
            or_(TenantAssignment.end_date.is_(None), TenantAssignment.end_date >= today),
        )
        return Room.room_id.in_(active)
    raise ValueError(f"Unhandled role {user.role}")  # a new role must be added here explicitly


def list_rooms_for_user(db: Session, user: User, today: date) -> list[Room]:
    stmt = select(Room).where(room_access_filter(user, today)).order_by(Room.name)
    return list(db.scalars(stmt))


def get_room_for_user(db: Session, user: User, room_id: uuid.UUID, today: date) -> Room:
    room = db.scalar(select(Room).where(Room.room_id == room_id, room_access_filter(user, today)))
    if room is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unit not found")
    return room
