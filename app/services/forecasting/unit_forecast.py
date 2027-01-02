import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Lock
from weakref import WeakValueDictionary

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.clock import as_utc, manila_day_start, manila_today
from app.models import Forecast, ForecastStatus, MeterReading, ReadingStatus, UtilityRate
from app.schemas.units import UnitConsumptionForecast
from app.services.forecasting.consumption import calculate_daily_consumption
from app.services.forecasting.predictor import (
    InsufficientForecastData,
    forecast_unit_consumption,
)
from app.services.summary import manila_day_start_of

MAX_READINGS = 5000
FORECAST_HISTORY_DAYS = 365

# Locks coalesce requests within a process; weak values allow idle keys to be reclaimed.
_FORECAST_LOCKS: WeakValueDictionary[
    tuple[uuid.UUID, date, date], asyncio.Lock
] = WeakValueDictionary()
_FORECAST_LOCKS_GUARD = Lock()


def insufficient_forecast(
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


def load_forecast_readings(
    db: Session,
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


def store_forecast(
    db: Session,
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
    db: Session,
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


async def _forecast_locked(
    db: Session,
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

    readings = load_forecast_readings(
        db,
        submeter_id,
        today,
        now,
        visible_from,
    )
    if readings.empty:
        result = insufficient_forecast(period_start, period_end)
        store_forecast(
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
        result = insufficient_forecast(period_start, period_end)
        store_forecast(
            db,
            submeter_id,
            period_start,
            period_end,
            ForecastStatus.INSUFFICIENT_DATA,
            generated_at=now,
            visibility_from=visible_from,
        )
        return result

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
    store_forecast(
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


async def forecast_for_period(
    db: Session,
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
    async with _forecast_lock(submeter_id, period_start, period_end):
        return await _forecast_locked(
            db,
            submeter_id,
            period_start,
            period_end,
            today,
            now,
            visible_from,
            latitude,
            longitude,
            utility_provider,
        )
