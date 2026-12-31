import uuid
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.core.clock import Now, as_utc, manila_today
from app.core.deps import DbSession, VerifiedUser
from app.models import MeterReading, ReadingStatus, Role
from app.schemas.units import ReadingOut, ReadingsPage, UnitOut, UnitSummary
from app.services.access import get_room_for_user, list_rooms_for_user, readings_visible_from
from app.services.summary import build_summary, manila_day_start_of

router = APIRouter(prefix="/v1/units", tags=["units"])

DEFAULT_DAYS = 30
MAX_DAYS = 366
MAX_READINGS = 5000


@router.get("", response_model=list[UnitOut])
def list_units(user: VerifiedUser, db: DbSession, now: Now) -> list[UnitOut]:
    """Units this user may see: own properties (landlord), active rooms (tenant), all (admin)."""
    return [
        UnitOut(id=r.room_id, name=r.name, property_id=r.property_id, property_name=r.property.name)
        for r in list_rooms_for_user(db, user, manila_today(now))
    ]


@router.get("/{unit_id}/summary", response_model=UnitSummary)
def unit_summary(unit_id: uuid.UUID, user: VerifiedUser, db: DbSession, now: Now) -> UnitSummary:
    today = manila_today(now)
    room = get_room_for_user(db, user, unit_id, today)  # 404 if not theirs
    return build_summary(db, room, now, since=readings_visible_from(db, user, room, today))


@router.get("/{unit_id}/readings", response_model=ReadingsPage)
def unit_readings(
    unit_id: uuid.UUID,
    user: VerifiedUser,
    db: DbSession,
    now: Now,
    from_date: date | None = Query(default=None, alias="from", description="First day, Manila time"),
    to_date: date | None = Query(default=None, alias="to", description="Last day (inclusive)"),
) -> ReadingsPage:
    """Meter readings of one unit, newest first, for whole Manila days.

    The range defaults to the last 30 days. A tenant only gets readings from their
    active tenancy (never the previous occupant's), and only ACCEPTED ones; asking for
    earlier days just narrows the range. Another unit, or an ended tenancy, is a 404.
    """
    today = manila_today(now)
    room = get_room_for_user(db, user, unit_id, today)  # 404 if not theirs
    visible_from = readings_visible_from(db, user, room, today)

    end = min(to_date or today, today)
    start = from_date or end - timedelta(days=DEFAULT_DAYS - 1)
    if start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "'from' must be on or before 'to'")
    if (end - start).days >= MAX_DAYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Ask for at most {MAX_DAYS} days at a time")
    if visible_from is not None:
        start = max(start, manila_today(visible_from))

    page = ReadingsPage(unit_id=room.room_id, from_date=start, to_date=end, readings=[])
    if room.submeter is None or start > end:
        return page

    stmt = select(MeterReading).where(
        MeterReading.submeter_id == room.submeter.submeter_id,
        MeterReading.captured_at >= manila_day_start_of(start),
        MeterReading.captured_at < manila_day_start_of(end + timedelta(days=1)),
    )
    if user.role == Role.TENANT:
        stmt = stmt.where(MeterReading.status == ReadingStatus.ACCEPTED, MeterReading.captured_at >= visible_from)
    rows = db.scalars(stmt.order_by(MeterReading.captured_at.desc()).limit(MAX_READINGS))
    page.readings = [
        ReadingOut(
            id=r.reading_id,
            captured_at=as_utc(r.captured_at),
            reading_kwh=r.reading_kwh,
            status=r.status.value,
            source=r.source.value,
        )
        for r in rows
    ]
    return page
