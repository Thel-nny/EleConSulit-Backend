
import httpx
import pandas as pd


ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


async def fetch_daily_weather(
    latitude: float,
    longitude: float,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:

    params = {
        "latitude": latitude,
        "longitude": longitude,
        "start_date": start_date,
        "end_date": end_date,
        "daily": "temperature_2m_mean",
        "timezone": "Asia/Manila",
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            ARCHIVE_URL,
            params=params,
        )

        response.raise_for_status()

    data = response.json()["daily"]

    return pd.DataFrame({
        "date": pd.to_datetime(data["time"]),
        "temperature": data["temperature_2m_mean"],
    })


async def fetch_temperature_forecast(
    latitude: float,
    longitude: float,
    forecast_days: int = 7,
) -> pd.DataFrame:

    params = {
        "latitude": latitude,
        "longitude": longitude,
        "daily": "temperature_2m_mean",
        "forecast_days": forecast_days,
        "timezone": "Asia/Manila",
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            FORECAST_URL,
            params=params,
        )

        response.raise_for_status()

    data = response.json()["daily"]

    return pd.DataFrame({
        "date": pd.to_datetime(data["time"]),
        "temperature": data["temperature_2m_mean"],
    })
