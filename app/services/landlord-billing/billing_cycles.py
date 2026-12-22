"""Preparing and closing a property's billing periods (billing cycles).

A period runs from the day after one cutoff to the next cutoff, inclusive, using the
property's SAVED settings at the moment it is prepared:
- cutoff_day decides the dates. Day 29-31 means the month's last day in shorter
  months, so cutoff 31 gives Jun 1-30, Jul 1-31, Aug 1-31, Sep 1-30...
- utility_provider decides which admin rate (utility_rates) the period bills with
  until the landlord enters the main-meter bill.

Automatically prepared periods follow the saved cutoff. The landlord may also
choose dates or append calendar-month cycles through December.
"""

import calendar
import uuid
from datetime import date, timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models import (
    Bill,
    BillingPeriod,
    BillingPeriodStatus,
    BillStatus,
    Property,
    Room,
    TenantAssignment,
    User,
    UtilityRate,
)
from app.schemas.properties import BillingPeriodDates, BillingPeriodOut


def cutoff_in_month(year: int, month: int, cutoff_day: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(cutoff_day, last_day))


def _shift_month(year: int, month: int, by: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + by
    return index // 12, index % 12 + 1


def cutoff_on_or_after(day: date, cutoff_day: int) -> date:
    candidate = cutoff_in_month(day.year, day.month, cutoff_day)
    if candidate >= day:
        return candidate
    return cutoff_in_month(*_shift_month(day.year, day.month, 1), cutoff_day)


def period_dates(cutoff_day: int, today: date, previous_end: date | None) -> tuple[date, date]:
    """Start and end (inclusive) of the next period.

    The first period of a property is the one containing today. After that, each
    period starts the day after the previous one ended.
    """
    if previous_end is not None:
        start = previous_end + timedelta(days=1)
        return start, cutoff_on_or_after(start, cutoff_day)
    end = cutoff_on_or_after(today, cutoff_day)
    previous_cutoff = cutoff_in_month(*_shift_month(end.year, end.month, -1), cutoff_day)
    return previous_cutoff + timedelta(days=1), end


def provider_rate(db: Session, provider: str, on: date) -> UtilityRate | None:
    """The admin's rate for this provider on that day (provider name case ignored)."""
    return db.scalar(
        select(UtilityRate)
        .where(
            func.lower(UtilityRate.provider) == provider.strip().lower(),
            UtilityRate.effective_from <= on,
            or_(UtilityRate.effective_to.is_(None), UtilityRate.effective_to >= on),
        )
        .order_by(UtilityRate.effective_from.desc())
        .limit(1)
    )


def latest_period(db: Session, prop: Property) -> BillingPeriod | None:
    return db.scalar(
        select(BillingPeriod)
        .where(BillingPeriod.property_id == prop.property_id)
        .order_by(BillingPeriod.start_date.desc())
        .limit(1)
    )


def prepare_next_period(
    db: Session, prop: Property, today: date, dates: BillingPeriodDates | None = None
) -> BillingPeriod:
    """Creates the property's next billing period from its saved cutoff day and provider."""
    db.scalar(select(Property.property_id).where(Property.property_id == prop.property_id).with_for_update())
    latest = latest_period(db, prop)
    if dates is not None:
        start, end = dates.start_date, dates.end_date
        if start < today.replace(day=1) or end < start:
            raise HTTPException(422, "Choose an ordered date range starting in the current month or later")
        if latest is not None and start <= latest.end_date:
            raise HTTPException(409, "Start after the latest billing cycle ends")
    elif prop.cutoff_day is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Set this property's cutoff day before preparing a billing cycle"
        )
    else:
        if latest is not None and latest.start_date > today:
            raise HTTPException(status.HTTP_409_CONFLICT, "The next billing cycle is already scheduled")
        start, end = period_dates(prop.cutoff_day, today, latest.end_date if latest else None)
    return _add_period(db, prop, start, end)


def _add_period(db: Session, prop: Property, start: date, end: date) -> BillingPeriod:
    rate = provider_rate(db, prop.utility_provider, start)
    period = BillingPeriod(
        billing_period_id=uuid.uuid4(),
        property_id=prop.property_id,
        start_date=start,
        end_date=end,
        utility_rate_id=rate.rate_id if rate else None,
        status=BillingPeriodStatus.OPEN,
    )
    db.add(period)
    return period


def schedule_remaining_year(
    db: Session, prop: Property, today: date, confirmed: list[BillingPeriodDates]
) -> list[BillingPeriod]:
    """Save the exact ranges that were displayed, or reject a stale plan in full."""
    db.scalar(select(Property.property_id).where(Property.property_id == prop.property_id).with_for_update())
    latest = latest_period(db, prop)
    start = today
    if latest is not None:
        start = max(today.replace(day=1), latest.end_date + timedelta(days=1))
    expected = []
    while start.year == today.year:
        end = cutoff_in_month(start.year, start.month, 31)
        expected.append(BillingPeriodDates(start_date=start, end_date=end))
        start = end + timedelta(days=1)
    if expected != confirmed:
        raise HTTPException(409, "The year-end schedule changed. Refresh the cycles and review the dates again")
    return [_add_period(db, prop, dates.start_date, dates.end_date) for dates in expected]


def get_period_for_landlord(
    db: Session, user: User, period_id: uuid.UUID, *, for_update: bool = False
) -> tuple[BillingPeriod, Property]:
    if for_update:
        # Schedule changes and bill issuance share the property lock.
        property_id = select(BillingPeriod.property_id).where(BillingPeriod.billing_period_id == period_id)
        db.scalar(
            select(Property.property_id)
            .where(Property.property_id == property_id.scalar_subquery(), Property.landlord_id == user.user_id)
            .with_for_update()
        )
    row = db.execute(
        select(BillingPeriod, Property)
        .join(Property, Property.property_id == BillingPeriod.property_id)
        .where(BillingPeriod.billing_period_id == period_id, Property.landlord_id == user.user_id)
    ).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Billing cycle not found")
    return row[0], row[1]


def _can_manage(period: BillingPeriod, has_bills: bool) -> bool:
    return (
        period.status == BillingPeriodStatus.OPEN
        and not has_bills
        and all(value is None for value in (
            period.main_bill_amount, period.main_meter_kwh, period.main_bill_photo_url, period.effective_rate_per_kwh
        ))
    )


def ensure_period_can_change(db: Session, period: BillingPeriod) -> None:
    has_bills = db.scalar(select(Bill.bill_id).where(Bill.billing_period_id == period.billing_period_id).limit(1))
    if not _can_manage(period, has_bills is not None):
        raise HTTPException(409, "Only open cycles without billing records can be edited or removed")


def edit_period(
    db: Session, period: BillingPeriod, prop: Property, today: date, dates: BillingPeriodDates
) -> None:
    ensure_period_can_change(db, period)
    start, end = dates.start_date, dates.end_date
    month_start = today.replace(day=1)
    if end < max(start, month_start) or (start < month_start and start != period.start_date):
        raise HTTPException(422, "Choose an ordered date range in the current month or later")
    overlap = db.scalar(
        select(BillingPeriod.billing_period_id)
        .where(
            BillingPeriod.property_id == prop.property_id,
            BillingPeriod.billing_period_id != period.billing_period_id,
            BillingPeriod.start_date <= end,
            BillingPeriod.end_date >= start,
        )
        .limit(1)
    )
    if overlap is not None:
        raise HTTPException(409, "These dates overlap another billing cycle")
    if start != period.start_date:
        rate = provider_rate(db, prop.utility_provider, start)
        period.utility_rate_id = rate.rate_id if rate else None
    period.start_date, period.end_date = start, end


def close_period(db: Session, period: BillingPeriod, prop: Property, today: date) -> BillingPeriod:
    """Ends readings for an OPEN period once its cutoff has passed, and prepares the next one
    (unless it was already scheduled). The period then waits for the landlord's main bill."""
    if period.status != BillingPeriodStatus.OPEN:
        raise HTTPException(status.HTTP_409_CONFLICT, "This billing cycle is already closed")
    if today <= period.end_date:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"This billing cycle can be closed after its cutoff date, {period.end_date:%B} {period.end_date.day}",
        )
    period.status = BillingPeriodStatus.AWAITING_MAIN_BILL
    following = db.scalar(
        select(BillingPeriod)
        .where(BillingPeriod.property_id == prop.property_id, BillingPeriod.start_date > period.end_date)
        .order_by(BillingPeriod.start_date)
        .limit(1)
    )
    if following is None:
        return prepare_next_period(db, prop, today)
    return following


# ---- What the app shows ------------------------------------------------------------------


def periods_out(db: Session, prop: Property, periods: list[BillingPeriod]) -> list[BillingPeriodOut]:
    ids = [p.billing_period_id for p in periods]
    stats: dict[uuid.UUID, tuple[int, int, date | None, int, int]] = {}
    if ids:
        newer = aliased(Bill)
        current = Bill.status.not_in((BillStatus.SUPERSEDED, BillStatus.PENDING_READING)) & ~select(newer.bill_id).where(
            newer.assignment_id == Bill.assignment_id,
            newer.billing_period_id == Bill.billing_period_id,
            newer.version > Bill.version,
        ).exists()
        rows = db.execute(
            select(
                Bill.billing_period_id,
                func.count(Bill.bill_id).filter(current),
                func.count(Bill.bill_id).filter(current, Bill.status == BillStatus.PAID),
                func.max(Bill.due_date).filter(current),
                func.count(func.distinct(TenantAssignment.room_id)).filter(current),
                func.count(Bill.bill_id),
            )
            .join(TenantAssignment, TenantAssignment.assignment_id == Bill.assignment_id)
            .where(Bill.billing_period_id.in_(ids))
            .group_by(Bill.billing_period_id)
        )
        stats = {row[0]: (row[1], row[2], row[3], row[4], row[5]) for row in rows}

    room_count = db.scalar(select(func.count(Room.room_id)).where(Room.property_id == prop.property_id)) or 0
    rate_ids = {p.utility_rate_id for p in periods if p.utility_rate_id}
    rates = {r.rate_id: r for r in db.scalars(select(UtilityRate).where(UtilityRate.rate_id.in_(rate_ids)))} if rate_ids else {}

    out = []
    for p in periods:
        total, paid, due, rooms_billed, records = stats.get(p.billing_period_id, (0, 0, None, 0, 0))
        rate = rates.get(p.utility_rate_id) if p.utility_rate_id else None
        if p.effective_rate_per_kwh is not None:
            rate_per_kwh, source = p.effective_rate_per_kwh, "main_bill"
        elif rate is not None:
            rate_per_kwh, source = rate.rate_per_kwh, "utility_rate"
        else:
            rate_per_kwh, source = None, None
        out.append(
            BillingPeriodOut(
                id=p.billing_period_id,
                property_id=p.property_id,
                start_date=p.start_date,
                end_date=p.end_date,
                status=p.status.value,
                can_manage=_can_manage(p, records > 0),
                provider=rate.provider if rate else prop.utility_provider,
                rate_per_kwh=rate_per_kwh,
                rate_source=source,
                rooms_included=rooms_billed if total else room_count,
                bills_total=total,
                bills_paid=paid,
                due_date=due,
            )
        )
    return out
