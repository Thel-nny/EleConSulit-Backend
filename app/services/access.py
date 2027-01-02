"""Who may see which room, which readings, which bills and which payment proofs.
Every endpoint that returns this data goes through here, so the rules are enforced
in the database query itself, not only by what the app shows.

Rooms and readings:
- ADMIN:    every room (reading review).
- LANDLORD: rooms in properties they own.
- TENANT:   rooms they have an active assignment in (today, Manila time), and only
            readings from the day their tenancy started. An ended or future tenancy
            gives no access at all.

Bills and payment proofs:
- TENANT:   bills of their ACTIVE tenancy, once sent (never drafts).
- LANDLORD: bills of rooms in properties they own.
- ADMIN:    none. Reading review does not grant access to bills or payment proof.

Something the user may not see is reported as 404, not 403, so a user cannot
discover which ids exist in other people's properties.
"""

import uuid
from datetime import date, datetime

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, false, func, or_, select, true
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.services.summary import manila_day_start_of
from app.models import Bill, BillStatus, Property, Role, Room, TenantAssignment, User


def _active(today: date) -> ColumnElement[bool]:
    """TenantAssignment rows active on `today`."""
    return TenantAssignment.revoked_at.is_(None) & (TenantAssignment.start_date <= today) & or_(
        TenantAssignment.end_date.is_(None), TenantAssignment.end_date >= today
    )


def room_access_filter(user: User, today: date) -> ColumnElement[bool]:
    """A WHERE clause on Room limited to the rooms this user may see."""
    if user.role == Role.ADMIN:
        return true()
    if user.role == Role.LANDLORD:
        owned = select(Property.property_id).where(Property.landlord_id == user.user_id)
        return Room.property_id.in_(owned)
    if user.role == Role.TENANT:
        active = select(TenantAssignment.room_id).where(
            TenantAssignment.tenant_id == user.user_id, _active(today)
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


def readings_visible_from(db: Session, user: User, room: Room, today: date) -> datetime | None:
    """First instant of readings this user may see in `room`; None = all history.

    Call only with a room from get_room_for_user. A tenant sees readings from the start
    of their active tenancy, never the previous occupant's.
    """
    if user.role != Role.TENANT:
        return None
    start = db.scalar(
        select(TenantAssignment.start_date)
        .where(
            TenantAssignment.tenant_id == user.user_id,
            TenantAssignment.room_id == room.room_id,
            _active(today),
        )
        .order_by(TenantAssignment.start_date.desc())
        .limit(1)
    )
    if start is None:  # get_room_for_user already refused this; never widen access
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unit not found")
    # During a same-day handoff the previous tenant's morning captures stay private.
    previous_end = db.scalar(select(func.max(TenantAssignment.revoked_at)).where(
        TenantAssignment.room_id == room.room_id, TenantAssignment.end_date == start,
    ))
    return as_utc(previous_end) if previous_end else manila_day_start_of(start)


def bill_access_filter(user: User, today: date) -> ColumnElement[bool]:
    """A WHERE clause on Bill limited to the bills this user may see."""
    if user.role == Role.TENANT:
        mine = select(TenantAssignment.assignment_id).where(
            TenantAssignment.tenant_id == user.user_id, _active(today)
        )
        return Bill.assignment_id.in_(mine) & Bill.status.not_in((BillStatus.DRAFT, BillStatus.PENDING_READING, BillStatus.SUPERSEDED))
    if user.role == Role.LANDLORD:
        owned = (
            select(TenantAssignment.assignment_id)
            .join(Room, Room.room_id == TenantAssignment.room_id)
            .join(Property, Property.property_id == Room.property_id)
            .where(Property.landlord_id == user.user_id)
        )
        return Bill.assignment_id.in_(owned)
    if user.role == Role.ADMIN:
        return false()  # administrators never see bills or payment proof
    raise ValueError(f"Unhandled role {user.role}")


def get_bill_for_user(db: Session, user: User, bill_id: uuid.UUID, today: date) -> Bill:
    bill = db.scalar(select(Bill).where(Bill.bill_id == bill_id, bill_access_filter(user, today)))
    if bill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bill not found")
    return bill
