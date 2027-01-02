"""Immutable, landlord-approved corrections to finalized bills."""

from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AuditLog, Bill, BillOverhead, BillStatus, TenantAssignment, User
from app.schemas.bills import BillRevisionIn

PHP = Decimal("0.01")
KWH = Decimal("0.001")


def revise_bill(db: Session, original: Bill, body: BillRevisionIn, user: User, now) -> Bill:
    db.refresh(original, with_for_update=True)
    if original.status not in (BillStatus.SENT, BillStatus.PAID, BillStatus.REVISED, BillStatus.OVERDUE):
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a finalized bill can be revised")
    if body.current_reading_kwh is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Current reading is required")
    if original.previous_reading_kwh is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Previous reading is not available")
    if body.current_reading_kwh < original.previous_reading_kwh:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Current reading cannot be below the previous reading")

    latest = db.scalar(
        select(Bill)
        .where(Bill.assignment_id == original.assignment_id, Bill.billing_period_id == original.billing_period_id)
        .order_by(Bill.version.desc())
        .limit(1)
    )
    if latest is None or latest.bill_id != original.bill_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "Revise the latest bill version")

    if body.current_reading_kwh != original.current_reading_kwh:
        assignment = db.get(TenantAssignment, original.assignment_id)
        if assignment is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Tenant assignment not found")
        if assignment.end_date and assignment.end_date == original.period_end:
            raise HTTPException(409, "The saved move-out reading is locked")

    consumed = (body.current_reading_kwh - original.previous_reading_kwh).quantize(KWH)
    total = (consumed * body.rate_per_kwh).quantize(PHP, rounding=ROUND_HALF_UP)
    version = (db.scalar(select(func.max(Bill.version)).where(
        Bill.assignment_id == original.assignment_id,
        Bill.billing_period_id == original.billing_period_id,
    )) or 0) + 1
    revised = Bill(
        assignment_id=original.assignment_id,
        billing_period_id=original.billing_period_id,
        version=version,
        revises_bill_id=original.bill_id,
        previous_reading_id=original.previous_reading_id,
        # Keep the capture and its photo as evidence. A corrected bill is not a new meter observation.
        current_reading_id=original.current_reading_id,
        previous_reading_kwh=original.previous_reading_kwh,
        current_reading_kwh=body.current_reading_kwh,
        total_kwh=consumed,
        rate_per_kwh=body.rate_per_kwh,
        provider_rate_per_kwh=body.provider_rate_per_kwh,
        electricity_charge=total,
        total_amount=total,
        period_end=original.period_end,
        status=BillStatus.REVISED,
        due_date=body.due_date or original.due_date,
        sent_at=now,
    )
    db.add(revised)
    db.flush()
    for position, item in enumerate(body.overheads, 1):
        db.add(BillOverhead(
            bill_id=revised.bill_id,
            position=position,
            reason=item.reason,
            amount_per_kwh=item.amount_per_kwh,
        ))
    db.add(AuditLog(
        user_id=user.user_id,
        action="bill.revised",
        entity_type="bill",
        entity_id=revised.bill_id,
        old_value={"bill_id": str(original.bill_id), "version": original.version, "status": original.status.value, "total_amount": str(original.total_amount)},
        new_value={"bill_id": str(revised.bill_id), "version": revised.version, "status": revised.status.value, "total_amount": str(revised.total_amount)},
        reason=body.reason,
    ))
    return revised
