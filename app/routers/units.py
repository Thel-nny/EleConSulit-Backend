import uuid
from datetime import date, datetime, timedelta
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select

from app.core.clock import Now, as_utc, manila_today
from app.core.config import settings
from app.core.deps import DbSession, VerifiedUser, require_role
from app.models import (
    ForecastStatus,
    MeterReading,
    ReadingStatus,
    Role,
    User,
)
from app.schemas.units import (
    ForecastEvaluation,
    ReadingOut,
    ReadingsPage,
    UnitConsumptionForecast,
    UnitOut,
    UnitSummary,
)
from app.services.access import get_room_for_user, list_rooms_for_user, readings_visible_from
from app.services.forecasting.backtesting import evaluate_historical_readings
from app.services.forecasting.evaluation import ALPHA
from app.services.forecasting.unit_forecast import (
    MAX_READINGS,
    forecast_for_period,
    insufficient_forecast,
    load_forecast_readings,
    store_forecast,
)
from app.services.summary import build_summary, manila_day_start_of

router = APIRouter(prefix="/v1/units", tags=["units"])
AdminUser = Annotated[User, Depends(require_role(Role.ADMIN))]

DEFAULT_DAYS = 30
MAX_DAYS = 366


def _month_end(day: date) -> date:
    if day.month == 12:
        next_month = date(day.year + 1, 1, 1)
    else:
        next_month = date(day.year, day.month + 1, 1)
    return next_month - timedelta(days=1)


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


@router.post("/{unit_id}/forecast", response_model=UnitConsumptionForecast)
async def unit_forecast(
    unit_id: uuid.UUID, user: VerifiedUser, db: DbSession, now: Now
) -> UnitConsumptionForecast:
    """Forecast this unit's calendar-month consumption using a Bayesian degree-day model."""
    today = manila_today(now)
    room = get_room_for_user(db, user, unit_id, today)
    period_start = date(today.year, today.month, 1)
    period_end = _month_end(today)
    visible_from = readings_visible_from(db, user, room, today)
    if visible_from is not None:
        period_start = max(period_start, manila_today(visible_from))

    if settings.weather_offline:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Forecasting is unavailable while weather data is offline",
        )

    submeter = room.submeter
    if (
        submeter is None
        or room.property.latitude is None
        or room.property.longitude is None
    ):
        result = insufficient_forecast(period_start, period_end)
        if submeter is not None:
            store_forecast(
                db,
                submeter.submeter_id,
                period_start,
                period_end,
                ForecastStatus.INSUFFICIENT_DATA,
                generated_at=now,
                visibility_from=visible_from,
            )
        return result

    try:
        return await forecast_for_period(
            db,
            submeter.submeter_id,
            period_start,
            period_end,
            today,
            now,
            visible_from,
            float(room.property.latitude),
            float(room.property.longitude),
            room.property.utility_provider,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Weather data is temporarily unavailable",
        ) from exc


@router.post("/{unit_id}/evaluate-forecast", response_model=ForecastEvaluation)
async def evaluate_unit_forecast(
    unit_id: uuid.UUID, admin: AdminUser, db: DbSession, now: Now
) -> ForecastEvaluation:
    """Compare the Bayesian model and daily-average baseline on held-out unit history."""
    today = manila_today(now)
    room = get_room_for_user(db, admin, unit_id, today)
    visible_from = readings_visible_from(db, admin, room, today)

    if settings.weather_offline:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Forecast evaluation is unavailable while weather data is offline",
        )

    submeter = room.submeter
    if (
        submeter is None
        or room.property.latitude is None
        or room.property.longitude is None
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Evaluation requires a submeter and property coordinates.",
        )

    readings = load_forecast_readings(
        db,
        submeter.submeter_id,
        today,
        now,
        visible_from,
    )
    if readings.empty:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No accepted meter readings are available for evaluation.",
        )

    try:
        result = await evaluate_historical_readings(
            readings,
            latitude=float(room.property.latitude),
            longitude=float(room.property.longitude),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Weather data is temporarily unavailable",
        ) from exc

    return ForecastEvaluation(
        training_days=int(result["training_days"]),
        test_days=int(result["test_days"]),
        test_start=date.fromisoformat(str(result["test_start"])),
        test_end=date.fromisoformat(str(result["test_end"])),
        model_mae_kwh=float(result["model_mae"]),
        model_rmse_kwh=float(result["model_rmse"]),
        baseline_mae_kwh=float(result["baseline_mae"]),
        baseline_rmse_kwh=float(result["baseline_rmse"]),
        wilcoxon_statistic=float(result["wilcoxon_statistic"]),
        wilcoxon_p_value=float(result["wilcoxon_p_value"]),
        alpha=ALPHA,
        significant_at_alpha=bool(result["significant_at_alpha"]),
        paired_days=int(result["paired_days"]),
        nonzero_error_differences=int(result["nonzero_error_differences"]),
        median_model_minus_baseline_absolute_error_kwh=float(
            result["median_model_minus_baseline_absolute_error"]
        ),
    )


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
