import uuid

from fastapi import APIRouter

from app.core.clock import Now, manila_today
from app.core.deps import DbSession, VerifiedUser
from app.schemas.units import UnitOut, UnitSummary
from app.services.access import get_room_for_user, list_rooms_for_user
from app.services.summary import build_summary

router = APIRouter(prefix="/v1/units", tags=["units"])


@router.get("", response_model=list[UnitOut])
def list_units(user: VerifiedUser, db: DbSession, now: Now) -> list[UnitOut]:
    """Units this user may see: own properties (landlord), active rooms (tenant), all (admin)."""
    return [
        UnitOut(id=r.room_id, name=r.name, property_id=r.property_id, property_name=r.property.name)
        for r in list_rooms_for_user(db, user, manila_today(now))
    ]


@router.get("/{unit_id}/summary", response_model=UnitSummary)
def unit_summary(unit_id: uuid.UUID, user: VerifiedUser, db: DbSession, now: Now) -> UnitSummary:
    room = get_room_for_user(db, user, unit_id, manila_today(now))  # 404 if not theirs
    return build_summary(db, room, now)
