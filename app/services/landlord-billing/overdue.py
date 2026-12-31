"""Only the latest unpaid version can age past its approved deadline."""

from datetime import date, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, aliased

from app.core.clock import get_now, manila_today
from app.core.config import settings
from app.db import SessionLocal
from app.models import Bill, BillStatus


def overdue_before(today: date) -> date | None:
    days = settings.billing_overdue_offset_days
    if days is None or days >= today.toordinal():
        return None
    return today - timedelta(days=days)


def unpaid_status(bill: Bill, today: date) -> BillStatus:
    before = overdue_before(today)
    if before is None and bill.status == BillStatus.OVERDUE:
        return BillStatus.OVERDUE
    if before and bill.due_date and bill.due_date < before:
        return BillStatus.OVERDUE
    return BillStatus.SENT


def transition(db: Session, today: date, *scope) -> None:
    before = overdue_before(today)
    if before is None:
        return
    newer = aliased(Bill)
    db.execute(update(Bill).where(
        *scope,
        Bill.status == BillStatus.SENT,
        Bill.due_date < before,
        ~select(newer.bill_id).where(
            newer.assignment_id == Bill.assignment_id,
            newer.billing_period_id == Bill.billing_period_id,
            newer.version > Bill.version,
        ).exists(),
    ).values(status=BillStatus.OVERDUE).execution_options(synchronize_session="fetch"))


def daily_transition() -> None:
    with SessionLocal.begin() as db:
        transition(db, manila_today(get_now()))
