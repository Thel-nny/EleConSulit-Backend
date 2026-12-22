
import numpy as np
import pandas as pd

from app.services.forecasting.bayesian import train_bayesian_model
from app.services.forecasting.degree_days import calculate_cdd
from app.services.forecasting.predictor import predict_consumption


CSV_PATH = "forecasting-dataset/dataset.csv"
BASE_TEMPERATURE = 24.0


def main():
    # 1. Load dataset
    df = pd.read_csv(
        CSV_PATH,
        encoding="utf-8-sig",
    )

    # 2. Parse and validate columns
    df["Time"] = pd.to_datetime(
        df["Time"],
        format="%d/%m/%Y %H:%M",
        errors="coerce",
    )

    df["kWh"] = pd.to_numeric(df["kWh"], errors="coerce")
    df["Temperature"] = pd.to_numeric(
        df["Temperature"], errors="coerce"
    )

    df = df.dropna(
        subset=["Time", "kWh", "Temperature"]
    )

    df = df.sort_values("Time")

    # 3. Check duplicate timestamps
    duplicates = df["Time"].duplicated().sum()

    if duplicates > 0:
        raise ValueError(
            f"Dataset contains {duplicates} duplicate timestamps."
        )

    # 4. Check hourly intervals
    intervals = df["Time"].diff().dropna()

    print("Time interval distribution:")
    print(intervals.value_counts().head())

    # 5. Aggregate hourly data into daily data
    daily = df.set_index("Time").resample("D").agg(
        kWh=("kWh", "sum"),
        Temperature=("Temperature", "mean"),
        hours=("kWh", "count"),
        unique_hours=("kWh", "size"),
    )

    # Retain only complete days
    daily = daily[
        (daily["hours"] == 24)
        & (daily["unique_hours"] == 24)
    ].copy()

    if len(daily) < 15:
        raise ValueError(
            "Not enough complete days for training and testing."
        )

    # 6. Calculate CDD
    daily["cdd"] = calculate_cdd(
        daily["Temperature"],
        base_temperature=BASE_TEMPERATURE,
    )

    # 7. Inspect dataset
    print("\nProcessed daily dataset:")
    print(daily.head())

    print("\nTotal complete days:", len(daily))
    print("Positive CDD days:", (daily["cdd"] > 0).sum())

    # 8. Chronological split
    # Reserve the latest 20% for testing
    train = daily.iloc[:-2].copy()
    test = daily.iloc[-2:].copy()

    if len(train) < 14 or len(test) == 0:
        raise ValueError("Insufficient training/testing data.")

    print("\nTraining days:", len(train))
    print("Testing days:", len(test))

    # 9. Train Bayesian model
    _, trace = train_bayesian_model(
        train["cdd"].to_numpy(),
        train["kWh"].to_numpy(),
        draws=2000,
        tune=2000,
    )

    # 10. Predict testing period
    forecast = predict_consumption(
        trace,
        test["cdd"].to_numpy(),
    )

    # 11. Compare actual and predicted values
    results = pd.DataFrame({
        "date": test.index,
        "actual_kWh": test["kWh"].to_numpy(),
        "predicted_kWh": forecast["daily_mean"],
        "lower_90": forecast["daily_lower"],
        "upper_90": forecast["daily_upper"],
    })

    actual = results["actual_kWh"].to_numpy()
    predicted = results["predicted_kWh"].to_numpy()

    mae = np.mean(np.abs(actual - predicted))
    rmse = np.sqrt(np.mean((actual - predicted) ** 2))

    coverage = np.mean(
        (actual >= results["lower_90"])
        & (actual <= results["upper_90"])
    ) * 100

    # 12. Display results
    print("\nActual vs predicted:")
    print(results.to_string(index=False))

    print("\nEvaluation:")
    print(f"MAE: {mae:.4f} kWh")
    print(f"RMSE: {rmse:.4f} kWh")
    print(f"90% interval coverage: {coverage:.2f}%")

    # 13. Save results
    results.to_csv(
        "forecasting-dataset/forecast_results.csv",
        index=False,
    )


if __name__ == "__main__":
    main()
