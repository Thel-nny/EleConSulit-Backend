import math

import pandas as pd
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.services.forecasting.bayesian import train_bayesian_model
from app.services.forecasting.consumption import calculate_daily_consumption
from app.services.forecasting.degree_days import calculate_daily_cdd
from app.services.forecasting.evaluation import (
    compare_methods,
    daily_average_baseline,
    heldout_weather_cdd,
)
from app.services.forecasting.predictor import predict_consumption
from app.services.forecasting.weather import fetch_daily_weather


MIN_TRAINING_DAYS = 14
DEFAULT_TEST_RATIO = 0.20


async def evaluate_historical_readings(
    readings: pd.DataFrame,
    latitude: float,
    longitude: float,
    test_ratio: float = DEFAULT_TEST_RATIO,
) -> dict[str, float | int | bool | str]:
    """Backtest the model and baseline on the latest portion of matched history."""
    if not 0 < test_ratio < 1:
        raise ValueError("Test ratio must be greater than zero and less than one.")

    consumption = calculate_daily_consumption(readings)
    if len(consumption) < MIN_TRAINING_DAYS + 1:
        raise ValueError(
            "Historical evaluation needs at least 15 daily consumption observations."
        )

    historical_weather = await fetch_daily_weather(
        latitude,
        longitude,
        consumption["date"].min().strftime("%Y-%m-%d"),
        consumption["date"].max().strftime("%Y-%m-%d"),
    )
    historical_weather = calculate_daily_cdd(
        historical_weather,
        settings.cdd_reference_temp_c,
    )
    daily = (
        consumption.merge(historical_weather, on="date", how="inner")
        .dropna(subset=["cdd", "consumption"])
        .sort_values("date")
        .reset_index(drop=True)
    )

    test_days = max(1, int(math.ceil(len(daily) * test_ratio)))
    train = daily.iloc[:-test_days].copy()
    test = daily.iloc[-test_days:].copy()
    if len(train) < MIN_TRAINING_DAYS or test.empty:
        raise ValueError(
            "Matched history must provide at least 14 training days and one test day."
        )

    _, trace = await run_in_threadpool(
        train_bayesian_model,
        train["cdd"].to_numpy(),
        train["consumption"].to_numpy(),
    )
    forecast = predict_consumption(
        trace,
        heldout_weather_cdd(train, test),
    )
    baseline = daily_average_baseline(train["consumption"].to_numpy(), len(test))
    comparison = compare_methods(
        test["consumption"].to_numpy(),
        forecast["daily_mean"],
        baseline,
    )

    return {
        **comparison,
        "training_days": len(train),
        "test_days": len(test),
        "test_start": test["date"].min().date().isoformat(),
        "test_end": test["date"].max().date().isoformat(),
    }
