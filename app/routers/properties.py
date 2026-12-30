"""A landlord's properties, their rooms (units) and submeters, and billing cycles.

Landlord-only: tenants and admins get 403. Another landlord's property, or a room in
it, is a 404 (app/services/properties.py). Pairing a camera device to a submeter is
NOT here:
"""

import uuid
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import email as mailer
from app.core.clock import Now, as_utc, manila_today
from app.core.config import settings
from app.services.access import _active
from app.models import Device, MeterReading, ReadingSource, ReadingStatus, Submeter, TenantAssignment
from app.core.deps import DbSession, require_role
from app.models import BillingPeriod, BillingPeriodStatus, Property, Role, Room, User, UtilityRate
from app.schemas.properties import (
    BillingPeriodDates,
    BillingPeriodOut,
    BillingYearSchedule,
    PropertyDetail,
    PropertyIn,
    PropertyPatch,
    RoomIn,
    RoomOut,
    RoomPatch,
    SubmeterIn,
)
from app.schemas.bills import CycleReadingsOut, IssueBillsIn, IssuedBillOut, MainBillIn
from app.schemas.units import MeterHistory, PropertyOut
from app.services.meter_history import meter_history
from app.services.landlord_billing import bill_issuing as issuing
from app.services.landlord_billing import billing_cycles as cycles
from app.services.capacity import check_capacity
from app.services.properties import (
    ensure_room_name_free,
    get_property_for_landlord,
    get_room_in_property,
    property_detail,
    room_out,
    save_submeter,
)

router = APIRouter(prefix="/v1", tags=["properties"])

LandlordUser = Annotated[User, Depends(require_role(Role.LANDLORD))]


def _check_reading_date(body: SubmeterIn, now) -> None:
    if body.initial_reading_date > manila_today(now):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The initial reading date can't be in the future")


# ---- Properties ----------------------------------------------------------------------------


@router.get("/properties", response_model=list[PropertyOut])
def my_properties(user: LandlordUser, db: DbSession) -> list[PropertyOut]:
    """Returns only the caller's properties."""
    rows = db.execute(
        select(Property, func.count(Room.room_id))
        .outerjoin(Room, Room.property_id == Property.property_id)
        .where(Property.landlord_id == user.user_id)
        .group_by(Property.property_id)
        .order_by(Property.name)
    ).all()
    return [
        PropertyOut(
            id=p.property_id,
            name=p.name,
            address=p.address,
            room_count=count,
            utility_provider=p.utility_provider,
            cutoff_day=p.cutoff_day,
        )
        for p, count in rows
    ]


@router.post("/properties", response_model=PropertyDetail, status_code=status.HTTP_201_CREATED)
def register_property(body: PropertyIn, user: LandlordUser, db: DbSession, now: Now) -> PropertyDetail:
    """Registers a property under the signed-in landlord, with its billing settings."""
    check_capacity(db, user, None, now)
    prop = Property(property_id=uuid.uuid4(), landlord_id=user.user_id, **body.model_dump())
    db.add(prop)
    db.commit()
    return property_detail(db, prop)


@router.get("/properties/{property_id}", response_model=PropertyDetail)
def get_property(property_id: uuid.UUID, user: LandlordUser, db: DbSession) -> PropertyDetail:
    return property_detail(db, get_property_for_landlord(db, user, property_id))


@router.patch("/properties/{property_id}", response_model=PropertyDetail)
def edit_property(property_id: uuid.UUID, body: PropertyPatch, user: LandlordUser, db: DbSession) -> PropertyDetail:
    """Edit details and billing settings. New settings apply to cycles prepared from now on."""
    prop = get_property_for_landlord(db, user, property_id)  # 404 if not theirs
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(prop, field, value)
    db.commit()
    return property_detail(db, prop)


@router.get("/utility-providers", response_model=list[str])
def utility_providers(_user: LandlordUser, db: DbSession) -> list[str]:
    """Providers the administrator keeps rates for, as suggestions for the property form."""
    return list(db.scalars(select(UtilityRate.provider).distinct().order_by(UtilityRate.provider)))


@router.get("/properties/{property_id}/rooms")
def room_management(property_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now):
    prop = get_property_for_landlord(db, user, property_id)
    # Only successful captures from the currently paired device count as device activity.
    latest = select(func.max(MeterReading.captured_at)).where(
        MeterReading.submeter_id == Submeter.submeter_id, MeterReading.device_id == Device.device_id,
        MeterReading.source == ReadingSource.DEVICE, MeterReading.status == ReadingStatus.ACCEPTED,
        MeterReading.reading_kwh.is_not(None), MeterReading.captured_at <= now,
    ).correlate(Submeter, Device).scalar_subquery()
    rows = db.execute(
        select(Room, Submeter.submeter_id, Device, latest, TenantAssignment.assignment_id, User)
        .select_from(Room)
        .outerjoin(Submeter, Submeter.room_id == Room.room_id)
        .outerjoin(Device, Device.submeter_id == Submeter.submeter_id)
        .outerjoin(TenantAssignment, (TenantAssignment.room_id == Room.room_id) & _active(manila_today(now)))
        .outerjoin(User, User.user_id == TenantAssignment.tenant_id)
        .where(Room.property_id == prop.property_id).order_by(Room.name)
    )
    result = []
    cutoff = now - timedelta(minutes=settings.reading_stale_after_minutes)
    for room, meter, device, captured, assignment_id, tenant in rows:
        last = as_utc(captured) if captured else None
        if not meter:
            health = "NO_METER"
        elif not device:
            health = "UNPAIRED"
        elif device.key_revoked_at:
            health = "DISABLED"
        elif not last:
            health = "WAITING"
        elif last < cutoff:
            health = "STALE"
        else:
            health = "READING"
        result.append(dict(id=room.room_id, name=room.name, health=health, last_reading=last,
                           tenant_name=tenant.display_name if tenant else None, assignment_id=assignment_id,
                           has_invite=room.join_code_set_at is not None))
    return dict(id=prop.property_id, name=prop.name, address=prop.address, rooms=result)


@router.get("/properties/{property_id}/rooms/{room_id}/history")
def room_history(
    property_id: uuid.UUID, room_id: uuid.UUID, user: LandlordUser, db: DbSession,
    kind: Literal["ocr", "forecasts"], through: date | None = None,
    cursor: uuid.UUID | None = None, limit: int = Query(10, ge=1, le=50),
) -> MeterHistory:
    prop = get_property_for_landlord(db, user, property_id)
    room = get_room_in_property(db, prop, room_id)
    if room.submeter is None:
        return MeterHistory(records=[])
    return meter_history(db, room.submeter.submeter_id, kind, through, cursor, limit)


# ---- Rooms and submeters -----------------------------------------------------------------


@router.post("/properties/{property_id}/rooms", response_model=RoomOut, status_code=status.HTTP_201_CREATED)
def add_room(property_id: uuid.UUID, body: RoomIn, user: LandlordUser, db: DbSession, now: Now) -> RoomOut:
    prop = get_property_for_landlord(db, user, property_id)
    check_capacity(db, user, prop, now)
    ensure_room_name_free(db, prop, body.name)
    if body.submeter is not None:
        _check_reading_date(body.submeter, now)
    room = Room(room_id=uuid.uuid4(), property=prop, name=body.name)
    db.add(room)
    if body.submeter is not None:
        save_submeter(db, room, body.submeter)
    db.commit()
    return room_out(db, room)


@router.patch("/properties/{property_id}/rooms/{room_id}", response_model=RoomOut)
def rename_room(
    property_id: uuid.UUID, room_id: uuid.UUID, body: RoomPatch, user: LandlordUser, db: DbSession
) -> RoomOut:
    prop = get_property_for_landlord(db, user, property_id)
    room = get_room_in_property(db, prop, room_id)
    ensure_room_name_free(db, prop, body.name, except_room=room)
    room.name = body.name
    db.commit()
    return room_out(db, room)


@router.put("/properties/{property_id}/rooms/{room_id}/submeter", response_model=RoomOut)
def set_submeter(
    property_id: uuid.UUID,
    room_id: uuid.UUID,
    body: SubmeterIn,
    user: LandlordUser,
    db: DbSession,
    now: Now,
) -> RoomOut:
    """Adds or updates the room's submeter details (not the camera: that's the admin's pairing)."""
    prop = get_property_for_landlord(db, user, property_id)
    room = get_room_in_property(db, prop, room_id)
    _check_reading_date(body, now)
    save_submeter(db, room, body)
    db.commit()
    db.refresh(room)
    return room_out(db, room)


# ---- Billing cycles ----------------------------------------------------------------------


@router.get("/properties/{property_id}/billing-periods", response_model=list[BillingPeriodOut])
def billing_periods(property_id: uuid.UUID, user: LandlordUser, db: DbSession) -> list[BillingPeriodOut]:
    """Newest first."""
    prop = get_property_for_landlord(db, user, property_id)
    periods = list(
        db.scalars(
            select(BillingPeriod)
            .where(BillingPeriod.property_id == prop.property_id)
            .order_by(BillingPeriod.start_date.desc())
        )
    )
    return cycles.periods_out(db, prop, periods)


@router.post(
    "/properties/{property_id}/billing-periods",
    response_model=BillingPeriodOut,
    status_code=status.HTTP_201_CREATED,
)
def prepare_billing_period(
    property_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now, dates: BillingPeriodDates | None = None
) -> BillingPeriodOut:
    """Prepares the next cycle from the property's saved cutoff day and utility provider."""
    prop = get_property_for_landlord(db, user, property_id)
    period = cycles.prepare_next_period(db, prop, manila_today(now), dates)
    db.commit()
    return cycles.periods_out(db, prop, [period])[0]


@router.post(
    "/properties/{property_id}/billing-periods/year-schedule",
    response_model=list[BillingPeriodOut],
    status_code=status.HTTP_201_CREATED,
)
def schedule_year(
    property_id: uuid.UUID, body: BillingYearSchedule, user: LandlordUser, db: DbSession, now: Now
) -> list[BillingPeriodOut]:
    prop = get_property_for_landlord(db, user, property_id)
    periods = cycles.schedule_remaining_year(db, prop, manila_today(now), body.periods)
    db.commit()
    return cycles.periods_out(db, prop, periods)


@router.patch("/billing-periods/{period_id}", response_model=BillingPeriodOut)
def update_billing_period(
    period_id: uuid.UUID, dates: BillingPeriodDates, user: LandlordUser, db: DbSession, now: Now
) -> BillingPeriodOut:
    period, prop = cycles.get_period_for_landlord(db, user, period_id, for_update=True)
    cycles.edit_period(db, period, prop, manila_today(now), dates)
    db.commit()
    return cycles.periods_out(db, prop, [period])[0]


@router.delete("/billing-periods/{period_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_billing_period(period_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now) -> Response:
    period, _ = cycles.get_period_for_landlord(db, user, period_id, for_update=True)
    if period.start_date <= manila_today(now):
        raise HTTPException(status.HTTP_409_CONFLICT, "Only upcoming billing cycles can be removed")
    cycles.ensure_period_can_change(db, period)
    db.delete(period)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/billing-periods/{period_id}/close", response_model=BillingPeriodOut)
def close_billing_period(period_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now, background: BackgroundTasks) -> BillingPeriodOut:
    """Closes a cycle after its cutoff and returns the next one (prepared if needed)."""
    period, prop = cycles.get_period_for_landlord(db, user, period_id, for_update=True)
    following = cycles.close_period(db, period, prop, manila_today(now))
    _save_drafts(db, prop, period, now, background)
    return cycles.periods_out(db, prop, [following])[0]


def _save_drafts(db: Session, prop: Property, period: BillingPeriod, now: datetime, background: BackgroundTasks) -> None:
    alerts = issuing.prepare_drafts(db, prop, period, now)
    db.commit()
    for message in alerts:
        background.add_task(mailer.send_email, *message)


@router.post("/billing-periods/{period_id}/drafts", response_model=CycleReadingsOut)
def refresh_drafts(period_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now, background: BackgroundTasks):
    """Retry missing boundaries after delayed readings are accepted."""
    period, prop = cycles.get_period_for_landlord(db, user, period_id, for_update=True)
    _save_drafts(db, prop, period, now, background)
    return issuing.cycle_readings(db, prop, period, now)


@router.put("/billing-periods/{period_id}/main-bill", response_model=BillingPeriodOut)
def record_main_bill(period_id: uuid.UUID, body: MainBillIn, user: LandlordUser,
                     db: DbSession, now: Now, background: BackgroundTasks):
    period, prop = cycles.get_period_for_landlord(db, user, period_id, for_update=True)
    if period.status == BillingPeriodStatus.BILLED:
        raise HTTPException(409, "This billing cycle is already billed")
    rate = (body.main_bill_amount / body.main_meter_kwh).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if not 0 < rate < 100_000_000:
        raise HTTPException(422, "Main bill rate is outside the supported range")
    period.main_bill_amount = body.main_bill_amount
    period.main_meter_kwh = body.main_meter_kwh
    period.effective_rate_per_kwh = rate
    _save_drafts(db, prop, period, now, background)
    return cycles.periods_out(db, prop, [period])[0]


# ---- Billing rooms from their readings ---------------------------------------------------


@router.get("/billing-periods/{period_id}/readings", response_model=CycleReadingsOut)
def cycle_readings(period_id: uuid.UUID, user: LandlordUser, db: DbSession, now: Now) -> CycleReadingsOut:
    """Each billable room's readings for the cycle (from its ESP32-CAM), tenant and bill status.
    Works before the cutoff too: readings then run up to today."""
    period, prop = cycles.get_period_for_landlord(db, user, period_id)
    return issuing.cycle_readings(db, prop, period, now)


@router.post(
    "/billing-periods/{period_id}/bills",
    response_model=list[IssuedBillOut],
    status_code=status.HTTP_201_CREATED,
)
def send_bills(
    period_id: uuid.UUID, body: IssueBillsIn, user: LandlordUser, db: DbSession, now: Now
) -> list[IssuedBillOut]:
    """Sends one bill per room listed (one room, or all at once): same rate, reasons and due
    date, each room's own readings. All or nothing."""
    period, prop = cycles.get_period_for_landlord(db, user, period_id, for_update=True)
    try:
        issued = issuing.issue_bills(db, user, prop, period, body, now)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return issued
