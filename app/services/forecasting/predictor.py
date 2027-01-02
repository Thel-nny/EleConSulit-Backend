import numpy as np
import pandas as pd
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.services.forecasting.consumption import (
    calculate_daily_consumption,
)

from app.services.forecasting.degree_days import (
    calculate_daily_cdd,
)

from app.services.forecasting.bayesian import (
    train_bayesian_model,
)

from app.services.forecasting.evaluation import daily_average_baseline

from app.services.forecasting.weather import (
    fetch_daily_weather,
    fetch_temperature_forecast,
)


class InsufficientForecastData(ValueError):
    """Raised when there is not enough matched consumption and weather history."""


def predict_consumption(
    trace,
    future_cdd: np.ndarray,
):
    """
    Generate Bayesian daily consumption predictions.

    Returns:
        Mean prediction
        90% prediction interval
    """

    future_cdd = np.asarray(future_cdd, dtype=float)

    posterior = trace.posterior

    alpha = posterior["alpha"].values.reshape(-1)
    beta = posterior["beta"].values.reshape(-1)
    sigma = posterior["sigma"].values.reshape(-1)

    rng = np.random.default_rng(42)

    predicted_mean = (
        alpha[:, None]
        + beta[:, None] * future_cdd[None, :]
    )

    # Include unexplained daily variation.
    samples = rng.normal(
        loc=predicted_mean,
        scale=sigma[:, None],
    )

    # Electricity consumption cannot be negative.
    samples = np.maximum(samples, 0)

    total_samples = samples.sum(axis=1)

    return {
        "daily_mean": samples.mean(axis=0).tolist(),
        "daily_lower": np.percentile(
            samples, 5, axis=0
        ).tolist(),
        "daily_upper": np.percentile(
            samples, 95, axis=0
        ).tolist(),
        "total_mean": float(total_samples.mean()),
        "total_lower": float(
            np.percentile(total_samples, 5)
        ),
        "total_upper": float(
            np.percentile(total_samples, 95)
        ),
    }





async def forecast_unit_consumption(
    readings: pd.DataFrame,
    latitude: float,
    longitude: float,
    future_start: str,
    future_end: str,
):
    """
    Forecast electricity consumption for one rental unit.

    This version assumes that sufficient historical
    electricity readings are already available.
    """

    # STEP 1: Calculate daily electricity consumption.
    consumption = calculate_daily_consumption(
        readings
    )

    if len(consumption) < 14:
        raise InsufficientForecastData(
            "Insufficient historical consumption data."
        )

    # STEP 2: Retrieve historical weather.
    historical_weather = await fetch_daily_weather(
        latitude,
        longitude,
        consumption["date"].min().strftime("%Y-%m-%d"),
        consumption["date"].max().strftime("%Y-%m-%d"),
    )

    # STEP 3: Calculate historical CDD.
    historical_weather = calculate_daily_cdd(
        historical_weather,
        settings.cdd_reference_temp_c,
    )

    # STEP 4: Combine consumption and weather.
    training_data = consumption.merge(
        historical_weather,
        on="date",
        how="inner",
    ).dropna(subset=["cdd", "consumption"])

    if len(training_data) < 14:
        raise InsufficientForecastData(
            "Insufficient matched consumption and weather data."
        )

    # STEP 5: Retrieve forecast weather (Open-Meteo supports at most 16 days).
    future_weather = await fetch_temperature_forecast(
        latitude,
        longitude,
        forecast_days=16,
    )

    # STEP 6: Use the historical mean CDD beyond the weather provider's horizon.
    future_weather = calculate_daily_cdd(
        future_weather,
        settings.cdd_reference_temp_c,
    )
    future_weather = future_weather[
        (future_weather["date"] >= pd.Timestamp(future_start))
        & (future_weather["date"] <= pd.Timestamp(future_end))
    ]
    future_dates = pd.date_range(future_start, future_end, freq="D")
    future_cdd = (
        future_weather.set_index("date")["cdd"]
        .reindex(future_dates)
    )
    historical_mean_cdd = float(training_data["cdd"].mean())
    weather_fallback_days = int(future_cdd.isna().sum())
    future_cdd = future_cdd.fillna(historical_mean_cdd)

    # Sampling is CPU-bound; do not block FastAPI's event loop.
    _, trace = await run_in_threadpool(
        train_bayesian_model,
        training_data["cdd"].to_numpy(),
        training_data["consumption"].to_numpy(),
    )
    forecast = predict_consumption(
        trace,
        future_cdd.to_numpy(),
    )
    baseline_daily = daily_average_baseline(
        training_data["consumption"].to_numpy(),
        len(future_dates),
    )

    return {
        "forecast": forecast,
        "baseline_forecast": {
            "daily_mean": float(training_data["consumption"].mean()),
            "total_mean": float(baseline_daily.sum()),
        },
        "future_weather": future_weather,
        "weather_fallback_days": weather_fallback_days,
    }
