"""Landlord billing: the readings each room is billed from, and sending the bills.

Include each tenancy intersecting the billed interval. At cutoff use the two
saved or eligible boundary readings. Move dates require same-day readings.

For early billing of a continuing tenancy the opening reading is:
1. the current reading of this tenancy's last bill in an earlier period: no kWh is
   ever billed twice or skipped between bills;
2. the latest accepted reading before the period started;
3. the submeter's starting reading.

Where it ends (current reading): the latest ACCEPTED reading inside the period, up to
the reading date. That is the ESP32-CAM's OCR reading once it passed validation (or
was approved on review). Billing before the cutoff is allowed: the bill then covers
the period's start to today (Bill.period_end).

The landlord may type a reading instead (the camera misread, or has none). It is saved
as a MANUAL reading and audit-logged, so the bill always points at a real reading.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.clock import MANILA, as_utc, manila_today
from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillingPeriodStatus,
    BillOverhead,
    BillStatus,
    MeterReading,
    Property,
    ReadingSource,
    ReadingStatus,
    Room,
    Submeter,
    TenantAssignment,
    User,
)
from app.schemas.bills import CycleReadingsOut, IssueBillsIn, IssuedBillOut, UnitReadingOut
from app.services.summary import manila_day_start_of

from .billing_cycles import periods_out, provider_rate
from .boundaries import boundary, tenancy_start

KWH = Decimal("0.001")
PHP = Decimal("0.01")


def reading_date(period: BillingPeriod, today: date) -> date:
    """The last day a bill sent today can cover."""
    return min(period.end_date, today)


def _format_mobile(mobile: str | None) -> str | None:
    """+639171234567 → 0917 123 4567"""
    if not mobile or not mobile.startswith("+63") or len(mobile) != 13:
        return mobile
    local = "0" + mobile[3:]
    return f"{local[:4]} {local[4:7]} {local[7:]}"


@dataclass
class BillableRoom:
    room: Room
    submeter: Submeter
    assignment: TenantAssignment
    tenant: User
    previous_kwh: Decimal | None
    previous_reading_id: uuid.UUID | None
    current: MeterReading | None
    reading_error: str | None
    sent_bill: Bill | None  # a SENT or PAID bill for this tenancy and period
    draft: Bill | None  # a pending hold or the saved draft to replace when sending


def _last_bill(db: Session, assignment: TenantAssignment, period: BillingPeriod) -> Bill | None:
    return db.scalar(
        select(Bill)
        .join(BillingPeriod, BillingPeriod.billing_period_id == Bill.billing_period_id)
        .where(
            Bill.assignment_id == assignment.assignment_id,
            Bill.billing_period_id != period.billing_period_id,
            BillingPeriod.start_date < period.start_date,
            Bill.status.not_in((BillStatus.SUPERSEDED, BillStatus.PENDING_READING)),
        )
        .order_by(BillingPeriod.start_date.desc(), Bill.version.desc())
        .limit(1)
    )


def _previous(db: Session, assignment: TenantAssignment, submeter: Submeter, period: BillingPeriod, since: datetime) -> tuple[Decimal | None, uuid.UUID | None]:
    last_bill = _last_bill(db, assignment, period)
    if last_bill is not None:
        return last_bill.current_reading_kwh, last_bill.current_reading_id
    before = db.scalar(
        select(MeterReading)
        .where(
            MeterReading.submeter_id == submeter.submeter_id,
            MeterReading.status == ReadingStatus.ACCEPTED,
            MeterReading.reading_kwh.is_not(None),
            MeterReading.captured_at >= since,
            MeterReading.captured_at < manila_day_start_of(period.start_date),
        )
        .order_by(MeterReading.captured_at.desc())
        .limit(1)
    )
    if before is not None:
        return before.reading_kwh, before.reading_id  # type: ignore[return-value]
    if since <= manila_day_start_of(submeter.initial_reading_date) <= manila_day_start_of(period.start_date):
        return submeter.initial_reading_kwh, None
    return None, None


def _current(db: Session, submeter: Submeter, since: datetime, until: date) -> tuple[MeterReading | None, str | None]:
    """Latest accepted reading in the period up to `until`, or why there is none."""
    window = (
        MeterReading.submeter_id == submeter.submeter_id,
        MeterReading.captured_at >= since,
        MeterReading.captured_at < manila_day_start_of(until + timedelta(days=1)),
    )
    accepted = db.scalar(
        select(MeterReading)
        .where(*window, MeterReading.status == ReadingStatus.ACCEPTED, MeterReading.reading_kwh.is_not(None))
        .order_by(MeterReading.captured_at.desc())
        .limit(1)
    )
    if accepted is not None:
        return accepted, None
    latest = db.scalar(select(MeterReading).where(*window).order_by(MeterReading.captured_at.desc()).limit(1))
    if latest is None:
        return None, "No camera reading yet this cycle."
    if latest.status == ReadingStatus.FLAGGED:
        return None, "The camera's latest reading is waiting for review."
    if latest.status == ReadingStatus.PENDING:
        return None, "The camera's latest photo is still being read."
    return None, "The camera couldn't read the meter this cycle."


def billable_rooms(db: Session, prop: Property, period: BillingPeriod, now: datetime) -> list[BillableRoom]:
    today = manila_today(now)
    until = reading_date(period, today)
    rows = db.execute(
        select(Room, Submeter, TenantAssignment, User)
        .join(Submeter, Submeter.room_id == Room.room_id)
        .join(TenantAssignment, TenantAssignment.room_id == Room.room_id)
        .join(User, User.user_id == TenantAssignment.tenant_id)
        .where(
            Room.property_id == prop.property_id,
            TenantAssignment.start_date <= until,
            or_(TenantAssignment.end_date.is_(None), TenantAssignment.end_date >= period.start_date),
        )
        .order_by(Room.name, TenantAssignment.start_date.desc(),
                  TenantAssignment.revoked_at.desc().nulls_first(), TenantAssignment.created_at.desc())
    ).all()

    out: list[BillableRoom] = []
    next_start = {}
    for room, submeter, assignment, tenant in rows:
        # Same-day handoff: access ended before the replacement was approved.
        handoff = assignment.revoked_at and assignment.end_date == next_start.get(room.room_id)
        if not handoff and room.room_id in next_start and (not assignment.end_date or assignment.end_date >= next_start[room.room_id]):
            raise HTTPException(409, "Resolve overlapping tenancies before billing this room")
        next_start[room.room_id] = assignment.start_date
        bills = list(
            db.scalars(
                select(Bill).where(
                    Bill.assignment_id == assignment.assignment_id,
                    Bill.billing_period_id == period.billing_period_id,
                    Bill.status != BillStatus.SUPERSEDED,
                ).order_by(Bill.version.desc())
            )
        )
        saved = bills[0] if bills else None
        since = tenancy_start(db, assignment)
        start = max(assignment.start_date, period.start_date)
        end = min(until, assignment.end_date or until)
        closed = today > period.end_date
        error = None
        if saved and saved.previous_reading_kwh is not None:
            previous_kwh, previous_id = saved.previous_reading_kwh, saved.previous_reading_id
        elif closed or start == assignment.start_date:
            first = boundary(db, submeter, assignment, start, opening=True, now=now, since=since)
            previous_kwh, previous_id = (first.reading_kwh, first.reading_id) if first else (None, None)
            if first and start > assignment.start_date:
                # The closing photo may carry a revised kWh value on the previous bill.
                last = _last_bill(db, assignment, period)
                if last and last.current_reading_id == first.reading_id:
                    previous_kwh = last.current_reading_kwh
            if not first and submeter.initial_reading_date == start and since <= manila_day_start_of(start):
                previous_kwh = submeter.initial_reading_kwh
        else:
            previous_kwh, previous_id = _previous(db, assignment, submeter, period, since)
        if saved and saved.current_reading_id:
            current = db.get(MeterReading, saved.current_reading_id)
        elif closed or end == assignment.end_date:
            current = boundary(db, submeter, assignment, end, opening=False, now=now, since=since)
            if not current:
                error = "No camera reading yet this cycle."
        else:
            current, error = _current(db, submeter, max(since, manila_day_start_of(start)), end)
        if previous_kwh is None:
            error = "Missing opening boundary reading."
        elif current and previous_id:
            previous = db.get(MeterReading, previous_id)
            if previous is not None and as_utc(current.captured_at) <= as_utc(previous.captured_at):
                current, error = None, "A separate closing reading is required."
        if current and current.reading_kwh is None:
            current, error = None, "The camera reading is missing."
        elif current and previous_kwh is not None:
            effective_current_kwh = (
                saved.current_reading_kwh
                if saved and saved.current_reading_kwh is not None
                else current.reading_kwh
            )
            if effective_current_kwh is not None and effective_current_kwh < previous_kwh:
                current, error = None, "The camera reading is lower than the previous one. Check the meter."
        out.append(
            BillableRoom(
                room=room,
                submeter=submeter,
                assignment=assignment,
                tenant=tenant,
                previous_kwh=previous_kwh,
                previous_reading_id=previous_id,
                current=current,
                reading_error=error,
                sent_bill=next((b for b in bills if b.status in (BillStatus.SENT, BillStatus.PAID, BillStatus.REVISED, BillStatus.OVERDUE)), None),
                draft=next((b for b in bills if b.status in (BillStatus.DRAFT, BillStatus.PENDING_READING)), None),
            )
        )
    return out


def cycle_readings(db: Session, prop: Property, period: BillingPeriod, now: datetime) -> CycleReadingsOut:
    today = manila_today(now)
    info = periods_out(db, prop, [period])[0]
    return CycleReadingsOut(
        cycle_id=period.billing_period_id,
        start_date=period.start_date,
        end_date=period.end_date,
        reading_date=reading_date(period, today),
        provider=info.provider,
        provider_rate=info.rate_per_kwh,
        units=[
            UnitReadingOut(
                unit_id=r.room.room_id,
                assignment_id=r.assignment.assignment_id,
                period_start=max(period.start_date, r.assignment.start_date),
                period_end=(r.sent_bill.period_end or period.end_date) if r.sent_bill else min(
                    reading_date(period, today), r.assignment.end_date or period.end_date
                ),
                unit_name=r.room.name,
                tenant_name=r.tenant.display_name,
                tenant_contact=_format_mobile(r.tenant.mobile),
                previous_kwh=r.previous_kwh,
                current_kwh=r.sent_bill.current_reading_kwh if r.sent_bill else r.current.reading_kwh if r.current else None,
                captured_at=as_utc(r.current.captured_at) if r.current else None,
                reading_error=r.reading_error,
                bill_status=(
                    "SENT" if r.sent_bill
                    else "PENDING_READING" if r.draft and r.draft.status == BillStatus.PENDING_READING
                    else "DRAFT" if r.draft
                    else "NOT_SENT"
                ),
                bill_id=r.sent_bill.bill_id if r.sent_bill else None,
            )
            for r in billable_rooms(db, prop, period, now)
        ],
    )


def prepare_drafts(db: Session, prop: Property, period: BillingPeriod, now: datetime) -> list[tuple[str, str, str]]:
    """Called under the property lock. Fill missing boundaries once, never reprice issued versions."""
    if manila_today(now) <= period.end_date:
        raise HTTPException(409, "Wait until the cutoff has passed")
    if period.status == BillingPeriodStatus.BILLED:
        return []
    reference = provider_rate(db, prop.utility_provider, period.start_date)
    period.utility_rate_id = reference.rate_id if reference else None
    rate = period.effective_rate_per_kwh
    if rate is None and reference:
        rate = reference.rate_per_kwh
    alerts = []
    rooms = billable_rooms(db, prop, period, now)
    if rooms and all(r.sent_bill for r in rooms):
        if period.status == BillingPeriodStatus.AWAITING_MAIN_BILL:
            period.status = BillingPeriodStatus.BILLED
        return []
    for r in rooms:
        if r.sent_bill:
            continue
        bill = r.draft or Bill(assignment_id=r.assignment.assignment_id, billing_period_id=period.billing_period_id)
        bill.previous_reading_id = r.previous_reading_id
        bill.previous_reading_kwh = r.previous_kwh
        bill.current_reading_id = r.current.reading_id if r.current else None
        bill.current_reading_kwh = r.current.reading_kwh if r.current else None
        bill.period_end = min(period.end_date, r.assignment.end_date or period.end_date)
        if r.previous_kwh is None or not r.current or r.current.reading_kwh is None:
            if not r.draft:
                landlord = db.get(User, prop.landlord_id)
                for recipient in (landlord, r.tenant):
                    if recipient is not None and recipient.email:
                        alerts.append((recipient.email, "Meter reading needed",
                                       f"{r.room.name}: billing through {bill.period_end} is on hold for a meter reading."))
            bill.status = BillStatus.PENDING_READING
            bill.total_kwh = bill.electricity_charge = bill.total_amount = None
        else:
            bill.status = BillStatus.DRAFT
            current_kwh = r.current.reading_kwh
            previous_kwh = r.previous_kwh
            total_kwh = (current_kwh - previous_kwh).quantize(KWH)
            bill.total_kwh = total_kwh
            bill.provider_rate_per_kwh = bill.rate_per_kwh = rate
            charge = (total_kwh * rate).quantize(PHP, rounding=ROUND_HALF_UP) if rate is not None else None
            bill.total_amount = bill.electricity_charge = charge
        db.add(bill)
    db.flush()
    return alerts


# ---- Sending


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)


def _audit(db: Session, user: User, action: str, entity_type: str, entity_id: uuid.UUID, old=None, new=None) -> None:
    db.add(
        AuditLog(
            user_id=user.user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            old_value=old,
            new_value=new,
        )
    )


def _manual_reading_time(until: date, now: datetime) -> datetime:
    """A typed reading belongs to the last billed day: now, or 23:59:59 Manila on that day."""
    end_of_day = datetime.combine(until, time(23, 59, 59), MANILA)
    return min(as_utc(now), end_of_day.astimezone(timezone.utc))


def issue_bills(
    db: Session, user: User, prop: Property, period: BillingPeriod, body: IssueBillsIn, now: datetime
) -> list[IssuedBillOut]:
    """Creates and sends one bill per room listed. All or nothing: if one room can't be
    billed, no bill is sent (the caller commits only on success)."""
    today = manila_today(now)
    if today < period.start_date:
        raise HTTPException(status.HTTP_409_CONFLICT, "This billing cycle hasn't started yet")
    until = reading_date(period, today)
    if body.due_date <= until:
        raise _unprocessable("The due date must be after the billing period ends")

    cutoff = today > period.end_date or period.status != BillingPeriodStatus.OPEN
    if cutoff and period.effective_rate_per_kwh is None:
        raise HTTPException(409, "Record the main utility bill before sending cutoff bills")
    rooms = billable_rooms(db, prop, period, now)
    issued: list[IssuedBillOut] = []
    for item in body.bills:
        matches = [r for r in rooms if r.room.room_id == item.unit_id
                   and (not item.assignment_id or r.assignment.assignment_id == item.assignment_id)]
        if not matches:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Room not found, or it has no tenant or submeter")
        if len(matches) != 1:
            raise HTTPException(409, "Choose an assignment_id for this room")
        r = matches[0]
        name = r.room.name
        end = min(until, r.assignment.end_date or until)
        if r.sent_bill is not None:
            raise HTTPException(409, f"{name}'s bill for this cycle was already sent")
        if r.previous_kwh is None or (r.draft and r.draft.status == BillStatus.PENDING_READING):
            raise HTTPException(409, f"{name} needs eligible boundary readings before sending")
        if item.previous_kwh not in (None, r.previous_kwh) and (r.draft or r.assignment.start_date >= period.start_date):
            raise HTTPException(409, "The saved opening boundary is locked")
        if r.draft or end == r.assignment.end_date:
            if not r.current or item.current_kwh not in (None, r.current.reading_kwh):
                raise HTTPException(409, "A matching saved closing boundary is required")

        # Previous reading: the landlord may correct it (logged).
        previous_kwh, previous_id = r.previous_kwh, r.previous_reading_id
        if item.previous_kwh is not None and item.previous_kwh != previous_kwh:
            _audit(
                db, user, "bill.previous_reading_changed", "room", r.room.room_id,
                old={"previous_kwh": str(previous_kwh)}, new={"previous_kwh": str(item.previous_kwh)},
            )
            previous_kwh, previous_id = item.previous_kwh, None

        # Current reading: the camera's, or one the landlord typed (saved as MANUAL).
        current = r.current
        if item.current_kwh is not None and (current is None or item.current_kwh != current.reading_kwh):
            typed = MeterReading(
                reading_id=uuid.uuid4(),
                submeter_id=r.submeter.submeter_id,
                source=ReadingSource.MANUAL,
                reading_kwh=item.current_kwh,
                status=ReadingStatus.ACCEPTED,
                captured_at=_manual_reading_time(until, now),
            )
            db.add(typed)
            db.flush()  # save it before the bill that points at it (no ORM relationship orders them)
            _audit(
                db, user, "reading.manual", "meter_reading", typed.reading_id,
                old={"reading_kwh": str(current.reading_kwh)} if current else None,
                new={"reading_kwh": str(item.current_kwh)},
            )
            current = typed
        if current is None or current.reading_kwh is None:
            raise _unprocessable(f"{name} has no reading to bill from. Type the meter reading in.")
        if current.reading_kwh < previous_kwh:
            raise _unprocessable(f"{name}: the current reading can't be lower than the previous one")

        total_kwh = (Decimal(current.reading_kwh) - Decimal(previous_kwh)).quantize(KWH)
        charge = (total_kwh * body.landlord_rate).quantize(PHP, rounding=ROUND_HALF_UP)

        version, revises = 1, None
        if r.draft is not None:  # a draft is replaced, never overwritten
            r.draft.status = BillStatus.SUPERSEDED
            version, revises = r.draft.version + 1, r.draft.bill_id

        bill = Bill(
            bill_id=uuid.uuid4(),
            assignment_id=r.assignment.assignment_id,
            billing_period_id=period.billing_period_id,
            version=version,
            revises_bill_id=revises,
            previous_reading_id=previous_id,
            current_reading_id=current.reading_id,
            previous_reading_kwh=previous_kwh,
            current_reading_kwh=current.reading_kwh,
            total_kwh=total_kwh,
            rate_per_kwh=body.landlord_rate,
            provider_rate_per_kwh=period.effective_rate_per_kwh or body.provider_rate,
            electricity_charge=charge,
            total_amount=charge,
            period_end=end if end < period.end_date or end == r.assignment.end_date else None,
            status=BillStatus.SENT,
            due_date=body.due_date,
            sent_at=now,
        )
        db.add(bill)
        db.flush()  # the bill row first, then its reasons
        for position, o in enumerate(body.overheads, start=1):
            db.add(
                BillOverhead(bill_id=bill.bill_id, position=position, reason=o.reason, amount_per_kwh=o.amount_per_kwh)
            )
        _audit(
            db, user, "bill.sent", "bill", bill.bill_id,
            new={"room": name, "total_kwh": str(total_kwh), "rate_per_kwh": str(body.landlord_rate), "total_amount": str(charge)},
        )
        r.sent_bill = bill
        issued.append(IssuedBillOut(unit_id=r.room.room_id, bill_id=bill.bill_id, total_amount=charge))

    # A closed cycle whose rooms all have a bill is now billed.
    if period.status == BillingPeriodStatus.AWAITING_MAIN_BILL and all(r.sent_bill for r in rooms):
        period.status = BillingPeriodStatus.BILLED
    return issued


def overheads_of(db: Session, bill_id: uuid.UUID) -> list[BillOverhead]:
    return list(db.scalars(select(BillOverhead).where(BillOverhead.bill_id == bill_id).order_by(BillOverhead.position)))
