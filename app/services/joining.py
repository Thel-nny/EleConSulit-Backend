"""Tenants joining a room by scanning the QR sticker on its submeter.

The sticker only identifies the room. Anyone near the meter can scan it (a past
tenant, a visitor), so scanning creates a PENDING JoinRequest; the tenant gets
access only when the landlord approves, which creates the TenantAssignment.
"""

import uuid
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import Select, or_, select, update
from sqlalchemy.orm import Session

from app.core.clock import manila_today
from app.core.codes import format_join_code, generate_join_code, hash_code, is_join_code, normalize_code
from app.models import JoinRequest, JoinRequestStatus, Room, TenantAssignment, User
from app.schemas.join import JoinCodeOut, JoinRequestOut
from app.services.access import _active, room_access_filter


def invalid_code() -> HTTPException:
    # One message for every failure, so the response does not reveal why.
    return HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find a room with that code")


def qr_payload(code: str) -> str:
    """What the sticker's QR encodes. Matches the app route src/app/(auth)/join/."""
    return f"eleconsulit://join?code={code}"


def set_join_code(room: Room, now: datetime) -> JoinCodeOut:
    """Gives the room a new sticker code. The previous sticker stops working."""
    code = generate_join_code()
    room.join_code_hash = hash_code(code)
    room.join_code_set_at = now
    return JoinCodeOut(
        room_id=room.room_id,
        room_name=room.name,
        property_name=room.property.name,
        code=format_join_code(code),
        qr_payload=qr_payload(code),
    )


def find_room_by_join_code(db: Session, raw_code: str, *, lock=False) -> Room | None:
    code = normalize_code(raw_code)
    if not is_join_code(code):
        return None
    stmt = select(Room).where(Room.join_code_hash == hash_code(code))
    return db.scalar(stmt.with_for_update() if lock else stmt)


def lock_room(db: Session, owner: User, room_id: uuid.UUID, now: datetime) -> Room:
    room = db.scalar(select(Room).where(
        Room.room_id == room_id, room_access_filter(owner, manila_today(now))
    ).with_for_update())
    if room is None:
        raise HTTPException(404, "Room not found")
    return room


def require_vacancy(db: Session, room_id: uuid.UUID, now: datetime) -> None:
    if db.scalar(select(TenantAssignment.assignment_id).where(
        TenantAssignment.room_id == room_id, TenantAssignment.revoked_at.is_(None),
        or_(TenantAssignment.end_date.is_(None), TenantAssignment.end_date >= manila_today(now)),
    )):
        raise HTTPException(409, "This room already has an overlapping tenancy")


def close_pending(db: Session, room_id: uuid.UUID, owner: User, now: datetime) -> None:
    db.execute(update(JoinRequest).where(
        JoinRequest.room_id == room_id, JoinRequest.status == JoinRequestStatus.PENDING
    ).values(status=JoinRequestStatus.DECLINED, decided_at=now, decided_by=owner.user_id))



def lives_in_room(db: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, now: datetime) -> bool:
    today = manila_today(now)
    return (
        db.scalar(
            select(TenantAssignment.assignment_id).where(
                TenantAssignment.tenant_id == tenant_id,
                TenantAssignment.room_id == room_id,
                _active(today),
            )
        )
        is not None
    )


def request_to_join(
    db: Session, tenant_id: uuid.UUID, room: Room, now: datetime
) -> tuple[JoinRequest, bool]:
    """Returns (request, created). Scanning the same sticker again returns the pending request."""
    if lives_in_room(db, tenant_id, room.room_id, now):
        raise HTTPException(status.HTTP_409_CONFLICT, "You are already connected to this room")
    require_vacancy(db, room.room_id, now)
    existing = db.scalar(
        select(JoinRequest).where(
            JoinRequest.tenant_id == tenant_id,
            JoinRequest.room_id == room.room_id,
            JoinRequest.status == JoinRequestStatus.PENDING,
        )
    )
    if existing is not None:
        return existing, False
    request = JoinRequest(
        room_id=room.room_id,
        tenant_id=tenant_id,
        status=JoinRequestStatus.PENDING,
        created_at=now,
    )
    request.room = room
    db.add(request)
    return request, True


def requests_for_landlord(landlord: User, now: datetime) -> Select[tuple[JoinRequest]]:
    """Join requests for rooms in the landlord's own properties only."""
    return (
        select(JoinRequest)
        .join(Room, Room.room_id == JoinRequest.room_id)
        .where(room_access_filter(landlord, manila_today(now)))
    )


def decide(
    db: Session, landlord: User, request_id: uuid.UUID, approve: bool, now: datetime
) -> JoinRequest:
    """Approves or declines a PENDING request. 404 if it is not for this landlord's room."""
    # Lock the room first, consistently with invitation rotation and removal.
    room_id = db.scalar(select(JoinRequest.room_id).where(JoinRequest.request_id == request_id))
    if room_id is None:
        raise HTTPException(404, "Request not found")
    room = lock_room(db, landlord, room_id, now)
    request = db.scalar(select(JoinRequest).where(JoinRequest.request_id == request_id)
                        .with_for_update().execution_options(populate_existing=True))
    if request is None or request.status != JoinRequestStatus.PENDING:
        raise HTTPException(409, "This request was already answered")
    if approve:
        require_vacancy(db, room_id, now)
        room.join_code_set_at = None

    request.status = JoinRequestStatus.APPROVED if approve else JoinRequestStatus.DECLINED
    request.decided_at = now
    request.decided_by = landlord.user_id
    if approve:
        db.flush()
        close_pending(db, room_id, landlord, now)
        db.add(
            TenantAssignment(
                tenant_id=request.tenant_id,
                room_id=request.room_id,
                start_date=manila_today(now),
                created_at=now,
            )
        )
    return request


def to_out(request: JoinRequest) -> JoinRequestOut:
    return JoinRequestOut(
        id=request.request_id,
        status=request.status,
        room_id=request.room_id,
        room_name=request.room.name,
        property_name=request.room.property.name,
        tenant_name=request.tenant.display_name,
        tenant_email=request.tenant.email,
        created_at=request.created_at,
        decided_at=request.decided_at,
    )


def decision_email(request: JoinRequest) -> tuple[str, str, str]:
    """(to, subject, body) telling the tenant the landlord's answer."""
    tenant = request.tenant
    place = f"{request.room.name} at {request.room.property.name}"
    if request.status == JoinRequestStatus.APPROVED:
        subject = "You're connected to your room"
        body = (
            f"Hi {tenant.first_name},\n\n"
            f"Your landlord approved your request. You are now connected to {place}.\n"
            f"Open the EleConSulit app to see your electricity usage and bills."
        )
    else:
        subject = "Your room request was not approved"
        body = (
            f"Hi {tenant.first_name},\n\n"
            f"Your landlord did not approve your request to join {place}.\n"
            f"If you think this is a mistake, please talk to your landlord and scan the "
            f"QR sticker on your meter again."
        )
    return tenant.email, subject, body
