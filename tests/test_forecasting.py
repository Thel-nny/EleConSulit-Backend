import asyncio

import numpy as np
import pandas as pd

from app.services.forecasting import predictor


def test_month_end_forecast_fills_weather_beyond_provider_horizon(monkeypatch):
    readings = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=15, freq="D"),
            "cumulative_kwh": np.arange(100, 115),
        }
    )
    future_values = {}
    monkeypatch.setattr(predictor.settings, "cdd_reference_temp_c", 25.0)

    async def historical_weather(_latitude, _longitude, start_date, end_date):
        return pd.DataFrame(
            {
                "date": pd.date_range(start_date, end_date, freq="D"),
                "temperature": [28.0] * len(pd.date_range(start_date, end_date, freq="D")),
            }
        )

    async def forecast_weather(_latitude, _longitude, forecast_days):
        assert forecast_days == 16
        return pd.DataFrame(
            {
                "date": pd.date_range("2026-01-16", periods=2, freq="D"),
                "temperature": [30.0, 30.0],
            }
        )

    monkeypatch.setattr(predictor, "fetch_daily_weather", historical_weather)
    monkeypatch.setattr(predictor, "fetch_temperature_forecast", forecast_weather)
    monkeypatch.setattr(predictor, "train_bayesian_model", lambda *_args: (None, object()))

    def fake_predict(_trace, future_cdd):
        future_values["cdd"] = future_cdd.tolist()
        return {
            "total_mean": 4.0,
            "total_lower": 3.0,
            "total_upper": 5.0,
        }

    monkeypatch.setattr(predictor, "predict_consumption", fake_predict)

    result = asyncio.run(
        predictor.forecast_unit_consumption(
            readings=readings,
            latitude=10.72,
            longitude=122.56,
            future_start="2026-01-16",
            future_end="2026-01-19",
        )
    )

    assert future_values["cdd"] == [5.0, 5.0, 3.0, 3.0]
    assert result["weather_fallback_days"] == 2
    assert len(result["future_weather"]) == 2
