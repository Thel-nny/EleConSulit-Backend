"""Room QR stickers and tenant join requests. See app/services/joining.py for the rules."""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core import email as mailer
from app.core.clock import Now, manila_today
from app.core.deps import DbSession, require_role
from app.models import JoinRequest, JoinRequestStatus, Role, TenantAssignment, User
from app.schemas.join import JoinCodeIn, JoinCodeOut, JoinRequestOut, RoomPreview
from app.services.access import _active
from app.services.joining import (
    close_pending,
    lock_room,
    require_vacancy,
    decide,
    decision_email,
    find_room_by_join_code,
    invalid_code,
    request_to_join,
    requests_for_landlord,
    set_join_code,
    to_out,
)

router = APIRouter(prefix="/v1", tags=["joining"])

LandlordUser = Annotated[User, Depends(require_role(Role.LANDLORD))]
TenantUser = Annotated[User, Depends(require_role(Role.TENANT))]


# ---- Landlord: the sticker -------------------------------------------------------------


@router.post("/rooms/{room_id}/join-code", response_model=JoinCodeOut)
def make_join_code(room_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now) -> JoinCodeOut:
    """Makes the code for the room's QR sticker. Calling it again REPLACES the code,
    so a lost or leaked sticker stops working. The plain code is only shown here, once.
    """
    room = lock_room(db, user, room_id, now)
    require_vacancy(db, room_id, now)
    close_pending(db, room_id, user, now)
    out = set_join_code(room, now)
    db.commit()
    return out


# ---- Anyone: what the app shows after a scan ---------------------------------------------


@router.post("/join-codes/check", response_model=RoomPreview)
def check_join_code(body: JoinCodeIn, db: DbSession) -> RoomPreview:
    """No login needed: the "Room found" screen comes before sign-up."""
    room = find_room_by_join_code(db, body.code)
    if room is None or room.join_code_set_at is None:
        raise invalid_code()
    return RoomPreview(room_name=room.name, property_name=room.property.name)


# ---- Tenant ---------------------------------------------------------------------------


@router.post("/join-requests", response_model=JoinRequestOut, status_code=status.HTTP_201_CREATED)
def create_join_request(
    body: JoinCodeIn, user: TenantUser, db: DbSession, now: Now, response: Response
) -> JoinRequestOut:
    """For a tenant who already has an account (e.g. moving to a new room).

    Scanning the same sticker twice returns the existing pending request (200).
    """
    room = find_room_by_join_code(db, body.code, lock=True)
    if room is None:
        raise invalid_code()
    if room.join_code_set_at is None:
        raise HTTPException(409, "This invitation has already been used")
    request, created = request_to_join(db, user.user_id, room, now)
    try:
        db.commit()
    except IntegrityError:
        # Double tap: the same request was saved a moment ago by another call.
        # Return that one; if there is none, it was a different error: re-raise.
        db.rollback()
        room = find_room_by_join_code(db, body.code, lock=True)
        if not room or not room.join_code_set_at:
            raise invalid_code()
        request, created = request_to_join(db, user.user_id, room, now)
        if created:
            raise
    if not created:
        response.status_code = status.HTTP_200_OK
    return to_out(request)


@router.get("/join-requests/mine", response_model=list[JoinRequestOut])
def my_join_requests(user: TenantUser, db: DbSession) -> list[JoinRequestOut]:
    """Newest first. The app shows "Waiting for your landlord" while the newest is PENDING."""
    stmt = (
        select(JoinRequest)
        .where(JoinRequest.tenant_id == user.user_id)
        .order_by(JoinRequest.created_at.desc())
    )
    return [to_out(r) for r in db.scalars(stmt)]


# ---- Landlord: answering requests -----------------------------------------------------


@router.get("/join-requests", response_model=list[JoinRequestOut])
def landlord_join_requests(
    user: LandlordUser,
    db: DbSession,
    now: Now,
    status_filter: Annotated[JoinRequestStatus, Query(alias="status")] = JoinRequestStatus.PENDING,
) -> list[JoinRequestOut]:
    """Requests for rooms in the landlord's own properties. Default: PENDING only."""
    stmt = (
        requests_for_landlord(user, now)
        .where(JoinRequest.status == status_filter)
        .order_by(JoinRequest.created_at)
    )
    return [to_out(r) for r in db.scalars(stmt)]


@router.post("/join-requests/{request_id}/approve", response_model=JoinRequestOut)
def approve_join_request(
    request_id: uuid.UUID,
    user: LandlordUser,
    db: DbSession,
    now: Now,
    background: BackgroundTasks,
) -> JoinRequestOut:
    """Creates the TenantAssignment: from now on the tenant can see the room."""
    request = decide(db, user, request_id, approve=True, now=now)
    db.commit()
    background.add_task(mailer.send_email, *decision_email(request))
    return to_out(request)


@router.post("/join-requests/{request_id}/decline", response_model=JoinRequestOut)
def decline_join_request(
    request_id: uuid.UUID,
    user: LandlordUser,
    db: DbSession,
    now: Now,
    background: BackgroundTasks,
) -> JoinRequestOut:
    request = decide(db, user, request_id, approve=False, now=now)
    db.commit()
    background.add_task(mailer.send_email, *decision_email(request))
    return to_out(request)


@router.delete("/rooms/{room_id}/tenants/{assignment_id}", status_code=204)
def remove_tenant(room_id: uuid.UUID, assignment_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now):
    room = lock_room(db, user, room_id, now)
    assignment = db.scalar(select(TenantAssignment).where(
        TenantAssignment.room_id == room_id, TenantAssignment.assignment_id == assignment_id,
        _active(manila_today(now)),
    ).with_for_update())
    if assignment is None:
        raise HTTPException(404, "Active tenant not found")
    assignment.revoked_at = now
    assignment.end_date = manila_today(now)
    room.join_code_hash = room.join_code_set_at = None
    close_pending(db, room_id, user, now)
    db.commit()
    return Response(status_code=204)
