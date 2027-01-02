import asyncio

import numpy as np
import pandas as pd

from app.services.forecasting import backtesting
from app.services.forecasting import predictor


def test_database_history_backtest_compares_both_methods_on_same_heldout_days(monkeypatch):
    readings = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=26, freq="D"),
            "cumulative_kwh": [100.0]
            + (100.0 + np.cumsum([1.0] * 20 + [10.0] * 5)).tolist(),
        }
    )
    captured = {}

    async def historical_weather(_latitude, _longitude, start_date, end_date):
        dates = pd.date_range(start_date, end_date, freq="D")
        return pd.DataFrame({"date": dates, "temperature": [25.0] * len(dates)})

    def fake_train(cdd, consumption):
        captured["training_consumption"] = consumption.tolist()
        return None, object()

    def fake_predict(_trace, future_cdd):
        captured["heldout_cdd"] = future_cdd.tolist()
        return {"daily_mean": [8.0] * len(future_cdd)}

    monkeypatch.setattr(backtesting, "fetch_daily_weather", historical_weather)
    monkeypatch.setattr(backtesting, "train_bayesian_model", fake_train)
    monkeypatch.setattr(backtesting, "predict_consumption", fake_predict)

    result = asyncio.run(
        backtesting.evaluate_historical_readings(
            readings,
            latitude=10.72,
            longitude=122.56,
        )
    )

    assert captured["training_consumption"] == [1.0] * 20
    assert captured["heldout_cdd"] == [1.0] * 5
    assert result["training_days"] == 20
    assert result["test_days"] == 5
    assert result["model_mae"] == 2.0
    assert result["baseline_mae"] == 9.0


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
    assert result["baseline_forecast"] == {
        "daily_mean": 1.0,
        "total_mean": 4.0,
    }
