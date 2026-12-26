
import numpy as np
import pandas as pd

from app.services.forecasting.bayesian import train_bayesian_model
from app.services.forecasting.degree_days import calculate_cdd
from app.services.forecasting.evaluation import (
    ALPHA,
    compare_methods,
    daily_average_baseline,
    heldout_weather_cdd,
)
from app.services.forecasting.predictor import predict_consumption


CSV_PATH = "forecasting-dataset/Copy of cleandata - Copy.csv"
OUTPUT_PATH = "forecasting-dataset/forecast_results.csv"

BASE_TEMPERATURE = 24.0

# Dataset records power every 15 minutes.
INTERVAL_MINUTES = 15
INTERVAL_HOURS = INTERVAL_MINUTES / 60

# 24 hours * 4 readings per hour = 96 readings per day.
EXPECTED_INTERVALS_PER_DAY = 96

# Reserve the latest 20% of complete days for testing.
TEST_RATIO = 0.20

MIN_TRAINING_DAYS = 14


def split_held_out_cycles(
    daily: pd.DataFrame,
    test_ratio: float = TEST_RATIO,
) -> tuple[pd.DataFrame, pd.DataFrame, list[pd.Period]]:
    """Split chronologically and require held-out outcomes in two ended months."""
    test_days = max(1, int(np.ceil(len(daily) * test_ratio)))
    train = daily.iloc[:-test_days].copy()
    test = daily.iloc[-test_days:].copy()

    if len(train) < MIN_TRAINING_DAYS:
        raise ValueError(
            f"Only {len(train)} training days available. "
            f"At least {MIN_TRAINING_DAYS} are required."
        )

    latest_observed_date = daily.index.max().date()
    completed_cycles = sorted(
        month
        for month in test.index.to_period("M").unique()
        if month.end_time.date() <= latest_observed_date
    )
    if len(completed_cycles) < 2:
        raise ValueError(
            "Held-out evidence must include daily outcomes from at least two "
            f"completed calendar billing cycles; found {len(completed_cycles)}."
        )

    return train, test, completed_cycles


def main():
    # 1. Load dataset
    df = pd.read_csv(
        CSV_PATH,
        encoding="utf-8-sig",
    )

    # Remove accidental whitespace around column names.
    df.columns = df.columns.str.strip()

    # 2. Validate required columns
    required_columns = [
        "date",
        "Power Consumption",
        "Outdoor Temperature",
    ]

    missing_columns = [
        column
        for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:
        raise ValueError(
            f"Missing required columns: {missing_columns}\n"
            f"Available columns: {df.columns.tolist()}"
        )

    # 3. Parse and validate data types
    df["date"] = pd.to_datetime(
        df["date"],
        errors="coerce",
    )

    df["Power Consumption"] = pd.to_numeric(
        df["Power Consumption"],
        errors="coerce",
    )

    df["Outdoor Temperature"] = pd.to_numeric(
        df["Outdoor Temperature"],
        errors="coerce",
    )


    df = df.dropna(
        subset=[
            "date",
            "Power Consumption",
            "Outdoor Temperature",
        ]
    )

    df = df.sort_values("date").reset_index(drop=True)

    if df.empty:
        raise ValueError("No valid dataset records found.")

    if (
        not np.isfinite(
            df[
                [
                    "Power Consumption",
                    "Outdoor Temperature",
                ]
            ].to_numpy(dtype=float)
        ).all()
    ):
        raise ValueError("Dataset contains infinite values.")

    if (df["Power Consumption"] < 0).any():
        raise ValueError("Power consumption cannot be negative.")

    # 4. Combine repeated readings at the same timestamp.
    duplicate_rows = int(df["date"].duplicated().sum())
    if duplicate_rows:
        df = (
            df.groupby("date", as_index=False)
            .agg(
                {
                    "Power Consumption": "mean",
                    "Outdoor Temperature": "mean",
                }
            )
        )
        print(
            "Duplicate timestamp rows combined:",
            duplicate_rows,
        )

    # 5. Check sampling intervals
    intervals = df["date"].diff().dropna()

    print("Time interval distribution:")
    print(intervals.value_counts().head())

    expected_interval = pd.Timedelta(
        minutes=INTERVAL_MINUTES
    )

    incorrect_intervals = intervals[
        intervals != expected_interval
    ]

    print(
        "\nIncorrect interval count:",
        len(incorrect_intervals),
    )

    # 6. Convert power (kW) into interval energy (kWh)
    #
    # Assumption: each recorded power value represents
    # the average power during its 15-minute interval.
    df["interval_kWh"] = (
        df["Power Consumption"] * INTERVAL_HOURS
    )

    # 7. Aggregate 15-minute observations into daily data
    daily = (
        df.set_index("date")
        .resample("D")
        .agg(
            kWh=("interval_kWh", "sum"),
            Temperature=("Outdoor Temperature", "mean"),
            intervals=("interval_kWh", "count"),
            unique_timestamps=("interval_kWh", "size"),
        )
    )

    # 8. Retain only complete days
    #
    # A complete day must contain exactly 96 records.
    daily = daily[
        (daily["intervals"] == EXPECTED_INTERVALS_PER_DAY)
        & (
            daily["unique_timestamps"]
            == EXPECTED_INTERVALS_PER_DAY
        )
    ].copy()

    if len(daily) < MIN_TRAINING_DAYS + 1:
        raise ValueError(
            "Not enough complete days for training and testing. "
            f"Found {len(daily)} complete days."
        )

    # 9. Calculate Cooling Degree Days
    daily["cdd"] = calculate_cdd(
        daily["Temperature"],
        base_temperature=BASE_TEMPERATURE,
    )

    # 10. Inspect processed dataset
    print("\nProcessed daily dataset:")
    print(daily.head())

    print("\nTotal complete days:", len(daily))
    print(
        "Positive CDD days:",
        (daily["cdd"] > 0).sum(),
    )

    print(
        "Average daily consumption:",
        round(daily["kWh"].mean(), 3),
        "kWh",
    )

    print(
        "Average daily temperature:",
        round(daily["Temperature"].mean(), 2),
        "°C",
    )

    # 11. Chronological train/test split with at least two completed cycles.
    train, test, completed_cycles = split_held_out_cycles(daily)

    print("\nTraining days:", len(train))
    print("Testing days:", len(test))

    print(
        "Training period:",
        train.index.min().date(),
        "to",
        train.index.max().date(),
    )

    print(
        "Testing period:",
        test.index.min().date(),
        "to",
        test.index.max().date(),
    )
    print("Held-out completed billing cycles:")
    for cycle in completed_cycles:
        cycle_days = int((test.index.to_period("M") == cycle).sum())
        print(f"  {cycle}: {cycle_days} held-out complete days")

    # 12. Train Bayesian Degree-Day Regression
    _, trace = train_bayesian_model(
        train["cdd"].to_numpy(),
        train["kWh"].to_numpy(),
        draws=2000,
        tune=2000,
    )

    # 13. Predict testing period without using its realized weather.
    # Historical mean CDD is the available-weather fallback for this replay.
    forecast_cdd = heldout_weather_cdd(train, test)
    forecast = predict_consumption(
        trace,
        forecast_cdd,
    )

    # 14. Compare both methods on identical held-out dates.
    baseline_prediction = daily_average_baseline(
        train["kWh"].to_numpy(),
        len(test),
    )
    results = pd.DataFrame({
        "date": test.index,
        "actual_kWh": test["kWh"].to_numpy(),
        "predicted_kWh": forecast["daily_mean"],
        "lower_90": forecast["daily_lower"],
        "upper_90": forecast["daily_upper"],
        "baseline_daily_average_kWh": baseline_prediction,
        "temperature_C": test["Temperature"].to_numpy(),
        "actual_cdd": test["cdd"].to_numpy(),
        "forecast_cdd_used": forecast_cdd,
    })

    actual = results["actual_kWh"].to_numpy()
    predicted = results["predicted_kWh"].to_numpy()
    baseline = results["baseline_daily_average_kWh"].to_numpy()
    results["model_absolute_error_kWh"] = np.abs(actual - predicted)
    results["baseline_absolute_error_kWh"] = np.abs(actual - baseline)
    comparison = compare_methods(actual, predicted, baseline)

    coverage = np.mean(
        (actual >= results["lower_90"])
        & (actual <= results["upper_90"])
    ) * 100

    # 15. Display results
    print("\nActual vs predicted:")
    print(results.to_string(index=False))

    print("\nHeld-out evaluation:")
    print(
        f"Bayesian model MAE: {comparison['model_mae']:.4f} kWh; "
        f"RMSE: {comparison['model_rmse']:.4f} kWh"
    )
    print(
        f"Daily-average baseline MAE: {comparison['baseline_mae']:.4f} kWh; "
        f"RMSE: {comparison['baseline_rmse']:.4f} kWh"
    )
    print(
        "Paired Wilcoxon signed-rank test on daily absolute errors "
        f"(two-sided, alpha={ALPHA:.2f}): "
        f"W={comparison['wilcoxon_statistic']:.4f}, "
        f"p={comparison['wilcoxon_p_value']:.6g}, "
        f"nonzero pairs={comparison['nonzero_error_differences']}/"
        f"{comparison['paired_days']}"
    )
    median_delta = comparison["median_model_minus_baseline_absolute_error"]
    if comparison["significant_at_alpha"]:
        if median_delta < 0:
            direction = "model has lower paired absolute error"
        elif median_delta > 0:
            direction = "baseline has lower paired absolute error"
        else:
            direction = "median paired absolute errors are tied"
        print(f"Result: statistically significant; {direction}.")
    else:
        print("Result: no statistically significant paired error difference.")
    print(f"90% interval coverage: {coverage:.2f}%")

    # 16. Save results
    results.to_csv(
        OUTPUT_PATH,
        index=False,
    )

    print(f"\nResults saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
