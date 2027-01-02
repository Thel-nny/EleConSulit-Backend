import pandas as pd


def calculate_daily_consumption(
    readings: pd.DataFrame,
) -> pd.DataFrame:
    """
    Expected columns:
        timestamp
        cumulative_kwh

    Returns daily electricity consumption.
    """

    df = readings.copy()

    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        utc=True,
    )

    # Convert to Philippine local time.
    df["timestamp"] = (
        df["timestamp"]
        .dt.tz_convert("Asia/Manila")
    )

    df = df.sort_values("timestamp")

    # Get the last accepted reading for each day.
    daily = (
        df.set_index("timestamp")["cumulative_kwh"]
        .resample("D")
        .last()
        .dropna()
    )

    result = daily.diff().dropna()

    result = result[result >= 0]

    return pd.DataFrame({
        "date": result.index.tz_localize(None),
        "consumption": result.values,
    })
