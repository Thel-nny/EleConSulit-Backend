"""Room QR stickers and tenant join requests. See app/services/joining.py for the rules."""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core import email as mailer
from app.core.clock import Now, manila_today
from app.core.deps import DbSession, require_role
from app.models import JoinRequest, JoinRequestStatus, Role, User
from app.schemas.join import JoinCodeIn, JoinCodeOut, JoinRequestOut, RoomPreview
from app.services.access import get_room_for_user
from app.services.joining import (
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
    room = get_room_for_user(db, user, room_id, manila_today(now))  # 404 if not theirs
    out = set_join_code(room, now)
    db.commit()
    return out


# ---- Anyone: what the app shows after a scan ---------------------------------------------


@router.post("/join-codes/check", response_model=RoomPreview)
def check_join_code(body: JoinCodeIn, db: DbSession) -> RoomPreview:
    """No login needed: the "Room found" screen comes before sign-up."""
    room = find_room_by_join_code(db, body.code)
    if room is None:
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
    room = find_room_by_join_code(db, body.code)
    if room is None:
        raise invalid_code()
    request, created = request_to_join(db, user.user_id, room, now)
    try:
        db.commit()
    except IntegrityError:
        # Double tap: the same request was saved a moment ago by another call.
        # Return that one; if there is none, it was a different error: re-raise.
        db.rollback()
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
