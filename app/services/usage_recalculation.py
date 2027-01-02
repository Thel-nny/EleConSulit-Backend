import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import MANILA, as_utc
from app.models import (
    AuditLog,
    Bill,
    BillStatus,
    BillingPeriod,
    MeterReading,
    ReadingStatus,
    Room,
    Submeter,
    TenantAssignment,
)

KWH = Decimal("0.001")
PHP = Decimal("0.01")


def _period_boundary(day: date) -> datetime:
    return datetime.combine(day, time.min, MANILA).astimezone(timezone.utc)


def _bill_snapshot(
    bill: Bill,
    *,
    previous_reading_id: uuid.UUID | None,
    previous_reading_kwh: Decimal,
    current_reading_id: uuid.UUID,
    current_reading_kwh: Decimal,
    total_kwh: Decimal,
    electricity_charge: Decimal,
    total_amount: Decimal,
) -> dict[str, str | None]:
    return {
        "status": bill.status.value,
        "previous_reading_id": str(previous_reading_id) if previous_reading_id else None,
        "current_reading_id": str(current_reading_id),
        "previous_reading_kwh": str(previous_reading_kwh),
        "current_reading_kwh": str(current_reading_kwh),
        "total_kwh": str(total_kwh),
        "electricity_charge": str(electricity_charge),
        "total_amount": str(total_amount),
    }


def recalculate_bills_for_submeter(
    db: Session,
    submeter: Submeter,
    *,
    trigger_reading_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
) -> None:
    """Refresh draft bills and record, but never apply, finalized-bill differences."""
    readings = list(
        db.scalars(
            select(MeterReading)
            .where(
                MeterReading.submeter_id == submeter.submeter_id,
                MeterReading.status == ReadingStatus.ACCEPTED,
                MeterReading.reading_kwh.is_not(None),
            )
        )
    )
    readings.sort(key=lambda reading: as_utc(reading.captured_at))

    bills = db.execute(
        select(Bill, BillingPeriod)
        .join(BillingPeriod, BillingPeriod.billing_period_id == Bill.billing_period_id)
        .join(TenantAssignment, TenantAssignment.assignment_id == Bill.assignment_id)
        .join(Room, Room.room_id == TenantAssignment.room_id)
        .where(
            Room.room_id == submeter.room_id,
            BillingPeriod.property_id == Room.property_id,
        )
        .order_by(BillingPeriod.start_date, Bill.version)
    )

    for bill, period in bills:
        start_at = _period_boundary(period.start_date)
        end_at = _period_boundary(period.end_date + timedelta(days=1))
        before_period = [
            reading for reading in readings if as_utc(reading.captured_at) < start_at
        ]
        during_period = [
            reading
            for reading in readings
            if start_at <= as_utc(reading.captured_at) < end_at
            and reading.reading_kwh is not None
        ]
        if not during_period:
            continue

        previous_reading = before_period[-1] if before_period else None
        previous_kwh = (
            previous_reading.reading_kwh
            if previous_reading is not None and previous_reading.reading_kwh is not None
            else submeter.initial_reading_kwh
        )
        previous_reading_id = (
            previous_reading.reading_id
            if previous_reading is not None and previous_reading.reading_kwh is not None
            else None
        )
        current_reading = during_period[-1]
        current_kwh = current_reading.reading_kwh
        if current_kwh is None:
            continue
        total_kwh = (current_kwh - previous_kwh).quantize(KWH)
        electricity_charge = (total_kwh * bill.rate_per_kwh).quantize(
            PHP, rounding=ROUND_HALF_UP
        )
        non_electric_amount = bill.total_amount - bill.electricity_charge
        total_amount = (electricity_charge + non_electric_amount).quantize(
            PHP, rounding=ROUND_HALF_UP
        )
        old_snapshot = {
            "status": bill.status.value,
            "previous_reading_id": (
                str(bill.previous_reading_id) if bill.previous_reading_id else None
            ),
            "current_reading_id": str(bill.current_reading_id),
            "previous_reading_kwh": str(bill.previous_reading_kwh),
            "current_reading_kwh": str(bill.current_reading_kwh),
            "total_kwh": str(bill.total_kwh),
            "electricity_charge": str(bill.electricity_charge),
            "total_amount": str(bill.total_amount),
        }
        new_snapshot = _bill_snapshot(
            bill,
            previous_reading_id=previous_reading_id,
            previous_reading_kwh=previous_kwh,
            current_reading_id=current_reading.reading_id,
            current_reading_kwh=current_kwh,
            total_kwh=total_kwh,
            electricity_charge=electricity_charge,
            total_amount=total_amount,
        )
        if old_snapshot == new_snapshot:
            continue

        trigger_affects_bill = trigger_reading_id in {
            previous_reading_id,
            current_reading.reading_id,
        }
        if bill.status == BillStatus.DRAFT:
            bill.previous_reading_id = previous_reading_id
            bill.current_reading_id = current_reading.reading_id
            bill.previous_reading_kwh = previous_kwh
            bill.current_reading_kwh = current_reading.reading_kwh
            bill.total_kwh = total_kwh
            bill.electricity_charge = electricity_charge
            bill.total_amount = total_amount
            db.add(
                AuditLog(
                    user_id=actor_id,
                    action="bill.draft_recalculated",
                    entity_type="bill",
                    entity_id=bill.bill_id,
                    old_value=old_snapshot,
                    new_value={
                        **new_snapshot,
                        "trigger_reading_id": str(trigger_reading_id),
                    },
                    reason="Draft recalculated from an accepted meter reading",
                )
            )
        elif bill.status in (BillStatus.SENT, BillStatus.PAID) and trigger_affects_bill:
            db.add(
                AuditLog(
                    user_id=actor_id,
                    action="bill.usage_discrepancy",
                    entity_type="bill",
                    entity_id=bill.bill_id,
                    old_value=old_snapshot,
                    new_value={
                        **new_snapshot,
                        "trigger_reading_id": str(trigger_reading_id),
                    },
                    reason="Accepted meter reading changes finalized bill usage",
                )
            )
