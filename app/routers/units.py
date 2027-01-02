import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Lock
from typing import Annotated
from weakref import WeakValueDictionary

import httpx
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.clock import Now, as_utc, manila_day_start, manila_today
from app.core.config import settings
from app.core.deps import DbSession, VerifiedUser, require_role
from app.models import (
    Forecast,
    ForecastStatus,
    MeterReading,
    ReadingStatus,
    Role,
    User,
    UtilityRate,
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
from app.services.forecasting.consumption import calculate_daily_consumption
from app.services.forecasting.evaluation import ALPHA
from app.services.forecasting.predictor import (
    InsufficientForecastData,
    forecast_unit_consumption,
)
from app.services.summary import build_summary, manila_day_start_of

router = APIRouter(prefix="/v1/units", tags=["units"])
AdminUser = Annotated[User, Depends(require_role(Role.ADMIN))]

DEFAULT_DAYS = 30
MAX_DAYS = 366
MAX_READINGS = 5000
FORECAST_HISTORY_DAYS = 365

# Locks coalesce requests within a process; weak values allow idle keys to be reclaimed.
_FORECAST_LOCKS: WeakValueDictionary[
    tuple[uuid.UUID, date, date], asyncio.Lock
] = WeakValueDictionary()
_FORECAST_LOCKS_GUARD = Lock()


def _month_end(day: date) -> date:
    if day.month == 12:
        next_month = date(day.year + 1, 1, 1)
    else:
        next_month = date(day.year, day.month + 1, 1)
    return next_month - timedelta(days=1)


def _insufficient_forecast(
    period_start: date, period_end: date, consumption_to_date: Decimal | None = None
) -> UnitConsumptionForecast:
    return UnitConsumptionForecast(
        status="insufficient_data",
        period_start=period_start,
        period_end=period_end,
        consumption_to_date_kwh=consumption_to_date,
        projected_remaining_kwh=None,
        projected_total_kwh=None,
        projected_total_lower_kwh=None,
        projected_total_upper_kwh=None,
        daily_average_baseline_remaining_kwh=None,
        daily_average_baseline_total_kwh=None,
        weather_fallback_days=0,
    )


def _load_forecast_readings(
    db: DbSession,
    submeter_id: uuid.UUID,
    today: date,
    now: datetime,
    visible_from: datetime | None,
) -> pd.DataFrame:
    visibility_start = as_utc(visible_from) if visible_from is not None else None
    earliest_history = today - timedelta(days=FORECAST_HISTORY_DAYS)
    visible_history_start = (
        manila_today(visibility_start)
        if visibility_start is not None
        else earliest_history
    )
    history_start = max(earliest_history, visible_history_start)
    statement = (
        select(MeterReading)
        .where(
            MeterReading.submeter_id == submeter_id,
            MeterReading.status == ReadingStatus.ACCEPTED,
            MeterReading.reading_kwh.is_not(None),
            MeterReading.captured_at >= manila_day_start_of(history_start),
            MeterReading.captured_at < manila_day_start(now),
        )
    )
    if visibility_start is not None:
        statement = statement.where(MeterReading.captured_at >= visibility_start)
    statement = statement.order_by(MeterReading.captured_at.desc()).limit(MAX_READINGS)
    rows = list(db.scalars(statement))
    rows.reverse()
    return pd.DataFrame(
        [
            {"timestamp": row.captured_at, "cumulative_kwh": float(row.reading_kwh)}
            for row in rows
        ],
        columns=["timestamp", "cumulative_kwh"],
    )


def _store_forecast(
    db: DbSession,
    submeter_id: uuid.UUID,
    period_start: date,
    period_end: date,
    status: ForecastStatus,
    consumption_to_date_kwh: Decimal | None = None,
    projected_total_kwh: Decimal | None = None,
    projected_total_lower_kwh: Decimal | None = None,
    projected_total_upper_kwh: Decimal | None = None,
    daily_average_baseline_remaining_kwh: Decimal | None = None,
    daily_average_baseline_total_kwh: Decimal | None = None,
    weather_fallback_days: int = 0,
    utility_provider: str | None = None,
    today: date | None = None,
    generated_at: datetime | None = None,
    visibility_from: datetime | None = None,
) -> None:
    projected_cost_mean = None
    projected_cost_low = None
    projected_cost_high = None
    if status == ForecastStatus.READY and utility_provider and today:
        rate = db.scalar(
            select(UtilityRate)
            .where(
                UtilityRate.provider == utility_provider,
                UtilityRate.effective_from <= today,
                (UtilityRate.effective_to.is_(None) | (UtilityRate.effective_to >= today)),
            )
            .order_by(UtilityRate.effective_from.desc())
            .limit(1)
        )
        if rate is not None:
            if projected_total_kwh is not None:
                projected_cost_mean = (projected_total_kwh * rate.rate_per_kwh).quantize(
                    Decimal("0.01")
                )
            if projected_total_lower_kwh is not None:
                projected_cost_low = (
                    projected_total_lower_kwh * rate.rate_per_kwh
                ).quantize(Decimal("0.01"))
            if projected_total_upper_kwh is not None:
                projected_cost_high = (
                    projected_total_upper_kwh * rate.rate_per_kwh
                ).quantize(Decimal("0.01"))

    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        insert_forecast = postgresql_insert
    elif dialect == "sqlite":
        insert_forecast = sqlite_insert
    else:
        raise RuntimeError(f"Forecast upsert is unsupported for database dialect {dialect!r}")

    values = {
        "submeter_id": submeter_id,
        "period_start": period_start,
        "period_end": period_end,
        "visibility_from": visibility_from,
        "status": status,
        "consumption_to_date_kwh": consumption_to_date_kwh,
        "projected_kwh": projected_total_kwh,
        "projected_total_lower_kwh": projected_total_lower_kwh,
        "projected_total_upper_kwh": projected_total_upper_kwh,
        "daily_average_baseline_remaining_kwh": daily_average_baseline_remaining_kwh,
        "daily_average_baseline_total_kwh": daily_average_baseline_total_kwh,
        "weather_fallback_days": weather_fallback_days,
        "projected_cost_mean": projected_cost_mean,
        "projected_cost_low": projected_cost_low,
        "projected_cost_high": projected_cost_high,
        "generated_at": generated_at or func.now(),
    }
    statement = insert_forecast(Forecast).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=[
            Forecast.submeter_id,
            Forecast.period_start,
            Forecast.period_end,
        ],
        set_={
            "visibility_from": statement.excluded.visibility_from,
            "status": statement.excluded.status,
            "consumption_to_date_kwh": statement.excluded.consumption_to_date_kwh,
            "projected_kwh": statement.excluded.projected_kwh,
            "projected_total_lower_kwh": statement.excluded.projected_total_lower_kwh,
            "projected_total_upper_kwh": statement.excluded.projected_total_upper_kwh,
            "daily_average_baseline_remaining_kwh": statement.excluded.daily_average_baseline_remaining_kwh,
            "daily_average_baseline_total_kwh": statement.excluded.daily_average_baseline_total_kwh,
            "weather_fallback_days": statement.excluded.weather_fallback_days,
            "projected_cost_mean": statement.excluded.projected_cost_mean,
            "projected_cost_low": statement.excluded.projected_cost_low,
            "projected_cost_high": statement.excluded.projected_cost_high,
            "generated_at": statement.excluded.generated_at,
        },
    )
    db.execute(statement)
    db.commit()


def _cached_forecast(
    db: DbSession,
    submeter_id: uuid.UUID,
    period_start: date,
    period_end: date,
    today: date,
    visibility_from: datetime | None,
) -> UnitConsumptionForecast | None:
    row = db.scalar(
        select(Forecast)
        .where(
            Forecast.submeter_id == submeter_id,
            Forecast.period_start == period_start,
            Forecast.period_end == period_end,
        )
        .execution_options(populate_existing=True)
    )
    if row is None or row.status != ForecastStatus.READY:
        return None
    if manila_today(row.generated_at) != today:
        return None
    if visibility_from is None:
        if row.visibility_from is not None:
            return None
    elif row.visibility_from is None or as_utc(row.visibility_from) != as_utc(visibility_from):
        return None

    if (
        row.consumption_to_date_kwh is None
        or row.projected_kwh is None
        or row.projected_total_lower_kwh is None
        or row.projected_total_upper_kwh is None
        or row.daily_average_baseline_remaining_kwh is None
        or row.daily_average_baseline_total_kwh is None
    ):
        return None

    consumption = row.consumption_to_date_kwh
    return UnitConsumptionForecast(
        status="ready",
        period_start=period_start,
        period_end=period_end,
        consumption_to_date_kwh=consumption,
        projected_remaining_kwh=(row.projected_kwh - consumption).quantize(
            Decimal("0.001")
        ),
        projected_total_kwh=row.projected_kwh,
        projected_total_lower_kwh=row.projected_total_lower_kwh,
        projected_total_upper_kwh=row.projected_total_upper_kwh,
        daily_average_baseline_remaining_kwh=row.daily_average_baseline_remaining_kwh,
        daily_average_baseline_total_kwh=row.daily_average_baseline_total_kwh,
        weather_fallback_days=row.weather_fallback_days,
    )


@asynccontextmanager
async def _forecast_lock(
    submeter_id: uuid.UUID, period_start: date, period_end: date
) -> AsyncIterator[None]:
    key = (submeter_id, period_start, period_end)
    with _FORECAST_LOCKS_GUARD:
        lock = _FORECAST_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _FORECAST_LOCKS[key] = lock

    async with lock:
        yield


async def _forecast_for_period(
    db: DbSession,
    submeter_id: uuid.UUID,
    period_start: date,
    period_end: date,
    today: date,
    now: datetime,
    visible_from: datetime | None,
    latitude: float,
    longitude: float,
    utility_provider: str | None,
) -> UnitConsumptionForecast:
    cached = _cached_forecast(
        db,
        submeter_id,
        period_start,
        period_end,
        today,
        visible_from,
    )
    if cached is not None:
        return cached

    readings = _load_forecast_readings(
        db,
        submeter_id,
        today,
        now,
        visible_from,
    )
    if readings.empty:
        result = _insufficient_forecast(period_start, period_end)
        _store_forecast(
            db,
            submeter_id,
            period_start,
            period_end,
            ForecastStatus.INSUFFICIENT_DATA,
            generated_at=now,
            visibility_from=visible_from,
        )
        return result

    try:
        result = await forecast_unit_consumption(
            readings=readings,
            latitude=latitude,
            longitude=longitude,
            future_start=today.isoformat(),
            future_end=period_end.isoformat(),
        )
    except InsufficientForecastData:
        result = _insufficient_forecast(period_start, period_end)
        _store_forecast(
            db,
            submeter_id,
            period_start,
            period_end,
            ForecastStatus.INSUFFICIENT_DATA,
            generated_at=now,
            visibility_from=visible_from,
        )
        return result
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Weather data is temporarily unavailable",
        ) from exc

    daily = calculate_daily_consumption(readings)
    actual_to_date = daily.loc[
        (daily["date"].dt.date >= period_start)
        & (daily["date"].dt.date < today),
        "consumption",
    ].sum()

    forecast = result["forecast"]
    actual_decimal = Decimal(str(actual_to_date)).quantize(Decimal("0.001"))
    remaining = Decimal(str(forecast["total_mean"])).quantize(Decimal("0.001"))
    baseline_remaining = Decimal(
        str(result["baseline_forecast"]["total_mean"])
    ).quantize(Decimal("0.001"))
    response = UnitConsumptionForecast(
        status="ready",
        period_start=period_start,
        period_end=period_end,
        consumption_to_date_kwh=actual_decimal,
        projected_remaining_kwh=remaining,
        projected_total_kwh=(actual_decimal + remaining).quantize(Decimal("0.001")),
        projected_total_lower_kwh=(
            actual_decimal + Decimal(str(forecast["total_lower"]))
        ).quantize(Decimal("0.001")),
        projected_total_upper_kwh=(
            actual_decimal + Decimal(str(forecast["total_upper"]))
        ).quantize(Decimal("0.001")),
        daily_average_baseline_remaining_kwh=baseline_remaining,
        daily_average_baseline_total_kwh=(actual_decimal + baseline_remaining).quantize(
            Decimal("0.001")
        ),
        weather_fallback_days=result["weather_fallback_days"],
    )
    _store_forecast(
        db,
        submeter_id,
        period_start,
        period_end,
        ForecastStatus.READY,
        consumption_to_date_kwh=actual_decimal,
        projected_total_kwh=(actual_decimal + remaining).quantize(Decimal("0.001")),
        projected_total_lower_kwh=(
            actual_decimal + Decimal(str(forecast["total_lower"]))
        ).quantize(Decimal("0.001")),
        projected_total_upper_kwh=(
            actual_decimal + Decimal(str(forecast["total_upper"]))
        ).quantize(Decimal("0.001")),
        daily_average_baseline_remaining_kwh=baseline_remaining,
        daily_average_baseline_total_kwh=(actual_decimal + baseline_remaining).quantize(
            Decimal("0.001")
        ),
        weather_fallback_days=result["weather_fallback_days"],
        utility_provider=utility_provider,
        today=today,
        generated_at=now,
        visibility_from=visible_from,
    )
    return response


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
        result = _insufficient_forecast(period_start, period_end)
        if submeter is not None:
            _store_forecast(
                db,
                submeter.submeter_id,
                period_start,
                period_end,
                ForecastStatus.INSUFFICIENT_DATA,
                generated_at=now,
                visibility_from=visible_from,
            )
        return result

    async with _forecast_lock(
        submeter.submeter_id,
        period_start,
        period_end,
    ):
        return await _forecast_for_period(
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

    readings = _load_forecast_readings(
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
