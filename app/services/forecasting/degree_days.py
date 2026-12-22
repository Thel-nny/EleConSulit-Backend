import numpy as np
import pandas as pd

DEFAULT_BASE_TEMPERATURE = 24.0

def calculate_cdd(temperatures: pd.Series, base_temperature: float = DEFAULT_BASE_TEMPERATURE) -> pd.Series:
    """
    Calculate Cooling Degree Days for each day.

    CDD = max(0, average_temperature - base_temperature)
    """
    return np.maximum(
            0,
            temperatures - base_temperature
        )

def calculate_daily_cdd(weather_data: pd.DataFrame, base_temperature: float = DEFAULT_BASE_TEMPERATURE) -> pd.Series:
    result = weather_data.copy()

    result["cdd"] = calculate_cdd(
        result["temperature"],
        base_temperature
    )

    return result