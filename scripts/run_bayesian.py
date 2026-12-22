# import numpy as np
# import pandas as pd

# from app.services.forecasting.degree_days import (
#     calculate_cdd,
# )

# from app.services.forecasting.bayesian import (
#     train_bayesian_model,
# )

# from app.services.forecasting.predictor import (
#     predict_consumption,
# )


# # Sample historical temperatures.
# temperatures = pd.Series([
#     27, 29, 30, 28, 31, 26, 27,
#     30, 32, 29, 28, 31, 30, 27,
#     29, 32, 31, 28, 30, 29, 27,
# ])

# # Calculate CDD.
# cdd = calculate_cdd(temperatures)

# # Generate illustrative electricity consumption.
# rng = np.random.default_rng(42)

# consumption = (
#     3.0 + (0.4 * cdd)
#     + rng.normal(0, 0.5, len(cdd))
# )

# # Train model.
# _, trace = train_bayesian_model(
#     cdd.values,
#     consumption,
#     draws=1000,
#     tune=1000,
# )

# # Inspect estimated parameters.
# print(
#     "Posterior summary:"
# )

# import arviz as az

# print(
#     az.summary(
#         trace,
#         var_names=["alpha", "beta", "sigma"],
#     )
# )

# # Predict future consumption.
# future_temperatures = np.array([
#     29, 30, 31, 28, 27, 30, 32
# ])

# future_cdd = calculate_cdd(
#     pd.Series(future_temperatures)
# ).values

# forecast = predict_consumption(
#     trace,
#     future_cdd,
# )

# print("\nForecast:")
# print(forecast)


import asyncio

from app.services.forecasting.generate_sample_data import (
    generate_sample_readings,
)

from app.services.forecasting.predictor import (
    forecast_unit_consumption,
)


async def main():

    # Generate fictional data.
    readings, weather = generate_sample_readings(
        days=30
    )

    print("Historical readings:")
    print(readings.head())

    print("\nHistorical weather:")
    print(weather.head())

    # Run forecasting.
    result = await forecast_unit_consumption(
        readings=readings,
        latitude=10.7202,
        longitude=122.5621,
        future_start="2026-12-22",
        future_end="2026-12-28",
    )

    print("\nFORECAST RESULTS")

    print(result["forecast"])

    print("\nFUTURE WEATHER")

    print(result["future_weather"])


if __name__ == "__main__":
    asyncio.run(main())
