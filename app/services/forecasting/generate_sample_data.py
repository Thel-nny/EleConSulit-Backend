
import numpy as np
import pandas as pd


def generate_sample_readings(days=30):
    rng = np.random.default_rng(42)

    dates = pd.date_range(
        start="2026-11-01",
        periods=days,
        freq="D",
    )

    # Simulate daily temperatures.
    temperatures = rng.uniform(
        26,
        33,
        size=days,
    )

    # Calculate CDD.
    cdd = np.maximum(
        0,
        temperatures - 24,
    )

    # Simulate electricity consumption.
    daily_consumption = (
        3.0
        + (0.4 * cdd)
        + rng.normal(0, 0.5, days)
    )

    daily_consumption = np.maximum(
        daily_consumption,
        0,
    )

    # Convert daily consumption to cumulative readings.
    cumulative = (
        1250 + np.cumsum(daily_consumption)
    )

    readings = pd.DataFrame({
        "timestamp": dates,
        "cumulative_kwh": cumulative,
    })

    weather = pd.DataFrame({
        "date": dates,
        "temperature": temperatures,
    })

    return readings, weather


if __name__ == "__main__":
    readings, weather = generate_sample_readings()

    print("SAMPLE ELECTRICITY READINGS")
    print(readings)

    print("\nSAMPLE WEATHER DATA")
    print(weather)
