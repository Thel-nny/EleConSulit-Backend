"""Builds GET /v1/units/{id}/summary: latest accepted reading, today's use, forecast range."""

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core.clock import as_utc, manila_day_start, manila_today
from app.core.config import settings
from app.models import Forecast, ForecastStatus, MeterReading, ReadingStatus, Room, Submeter
from app.schemas.units import ForecastOut, UnitSummary

KWH = Decimal("0.001")
PHP = Decimal("0.01")

INSUFFICIENT = ForecastOut(
    status="insufficient_data", mean_php=None, lower_php=None, upper_php=None, period_end=None
)


def _kwh(value: Decimal | None) -> Decimal | None:
    return None if value is None else Decimal(value).quantize(KWH)


def _php(value: Decimal | None) -> Decimal | None:
    return None if value is None else Decimal(value).quantize(PHP)


def _latest_accepted(db: Session, submeter_id, before: datetime | None = None) -> MeterReading | None:
    stmt = select(MeterReading).where(
        MeterReading.submeter_id == submeter_id,
        MeterReading.status == ReadingStatus.ACCEPTED,
        MeterReading.reading_kwh.is_not(None),
    )
    if before is not None:
        stmt = stmt.where(MeterReading.captured_at < before)
    return db.scalar(stmt.order_by(MeterReading.captured_at.desc()).limit(1))


def _forecast(db: Session, submeter: Submeter, now: datetime) -> ForecastOut:
    row = db.scalar(
        select(Forecast)
        .where(Forecast.submeter_id == submeter.submeter_id, Forecast.period_end >= manila_today(now))
        .order_by(Forecast.generated_at.desc())
        .limit(1)
    )
    if row is None:
        return INSUFFICIENT
    amounts = (row.projected_cost_mean, row.projected_cost_low, row.projected_cost_high)
    if row.status != ForecastStatus.READY or any(a is None for a in amounts):
        return INSUFFICIENT.model_copy(update={"period_end": row.period_end})
    return ForecastOut(
        status="ready",
        mean_php=_php(row.projected_cost_mean),
        lower_php=_php(row.projected_cost_low),
        upper_php=_php(row.projected_cost_high),
        period_end=row.period_end,
    )


def build_summary(db: Session, room: Room, now: datetime) -> UnitSummary:
    submeter = room.submeter
    if submeter is None:  # room registered but no submeter set up yet
        return UnitSummary(
            unit_id=room.room_id,
            cumulative_kwh=None,
            consumption_today_kwh=None,
            reading_at=None,
            reading_status="none",
            has_pending_review=False,
            forecast=INSUFFICIENT,
        )

    latest = _latest_accepted(db, submeter.submeter_id)

    # Is a newer reading waiting for review? (The app shows "being checked".)
    pending = select(MeterReading.reading_id).where(
        MeterReading.submeter_id == submeter.submeter_id,
        MeterReading.status.in_([ReadingStatus.PENDING, ReadingStatus.FLAGGED]),
    )
    if latest is not None:
        pending = pending.where(MeterReading.captured_at > latest.captured_at)
    has_pending_review = bool(db.scalar(select(exists(pending))))

    if latest is None:
        return UnitSummary(
            unit_id=room.room_id,
            cumulative_kwh=None,
            consumption_today_kwh=None,
            reading_at=None,
            reading_status="none",
            has_pending_review=has_pending_review,
            forecast=_forecast(db, submeter, now),
        )

    reading_at = as_utc(latest.captured_at)
    stale_after = timedelta(minutes=settings.reading_stale_after_minutes)
    reading_status = "stale" if as_utc(now) - reading_at > stale_after else "fresh"

    # Today's use = latest reading today - last reading before midnight (Manila).
    # Falls back to the landlord's initial reading for a meter set up today.
    consumption_today = None
    day_start = manila_day_start(now)
    if reading_at >= day_start:
        baseline = _latest_accepted(db, submeter.submeter_id, before=day_start)
        if baseline is not None:
            consumption_today = latest.reading_kwh - baseline.reading_kwh
        elif submeter.initial_reading_date <= manila_today(now):
            consumption_today = latest.reading_kwh - submeter.initial_reading_kwh

    return UnitSummary(
        unit_id=room.room_id,
        cumulative_kwh=_kwh(latest.reading_kwh),
        consumption_today_kwh=_kwh(consumption_today),
        reading_at=reading_at,
        reading_status=reading_status,
        has_pending_review=has_pending_review,
        forecast=_forecast(db, submeter, now),
    )
