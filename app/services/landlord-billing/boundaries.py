"""Select accepted readings at inclusive Manila tenancy and billing boundaries."""

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.models import MeterReading, ReadingStatus, Submeter, TenantAssignment
from app.services.summary import manila_day_start_of

DAY = timedelta(hours=24)


def tenancy_start(db: Session, tenancy: TenantAssignment) -> datetime:
    """Exclude earlier occupants' captures on the day of a handoff."""
    previous_end = db.scalar(select(TenantAssignment.revoked_at).where(
        TenantAssignment.room_id == tenancy.room_id,
        TenantAssignment.assignment_id != tenancy.assignment_id,
        TenantAssignment.end_date == tenancy.start_date,
        TenantAssignment.revoked_at <= tenancy.created_at,
    ).order_by(TenantAssignment.revoked_at.desc()).limit(1))
    return as_utc(previous_end) if previous_end else manila_day_start_of(tenancy.start_date)


def boundary(db: Session, meter: Submeter, tenancy: TenantAssignment, day: date,
             *, opening: bool, now: datetime, since: datetime | None = None) -> MeterReading | None:
    # A period ends at the midnight after its inclusive last day. On a move
    # date, require a capture on that exact local day, never outside the tenancy.
    midnight = manila_day_start_of(day)
    target = midnight if opening else midnight + DAY
    lower = max(target - DAY, since or tenancy_start(db, tenancy))
    upper = min(target + DAY, as_utc(now))
    query = select(MeterReading).where(
        MeterReading.submeter_id == meter.submeter_id,
        MeterReading.status == ReadingStatus.ACCEPTED,
        MeterReading.reading_kwh >= 0,
        MeterReading.captured_at.between(lower, upper),
    )
    if tenancy.revoked_at:
        query = query.where(MeterReading.captured_at <= tenancy.revoked_at)
    if tenancy.end_date:
        query = query.where(MeterReading.captured_at < manila_day_start_of(tenancy.end_date) + DAY)
    if opening and day == tenancy.start_date:
        query = query.where(MeterReading.captured_at < midnight + DAY)
    if not opening and day == tenancy.end_date:
        query = query.where(MeterReading.captured_at >= midnight)
    # The two adjacent indexed captures suffice, even for high-frequency meters.
    before = db.scalar(query.where(MeterReading.captured_at <= target)
                       .order_by(MeterReading.captured_at.desc()).limit(1))
    after = db.scalar(query.where(MeterReading.captured_at > target)
                      .order_by(MeterReading.captured_at).limit(1))
    if before and after:
        return min((before, after), key=lambda r: abs(as_utc(r.captured_at) - target))
    return before or after
