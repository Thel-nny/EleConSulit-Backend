import numpy as np
import pandas as pd
from scipy.stats import wilcoxon


ALPHA = 0.05


def daily_average_baseline(
    training_consumption: np.ndarray,
    forecast_days: int,
) -> np.ndarray:
    """Predict each future day using the training-period average consumption."""
    values = np.asarray(training_consumption, dtype=float)
    if values.ndim != 1 or values.size == 0 or not np.isfinite(values).all():
        raise ValueError("Training consumption must contain finite daily values.")
    if forecast_days < 0:
        raise ValueError("Forecast days cannot be negative.")

    return np.full(forecast_days, float(values.mean()), dtype=float)


def heldout_weather_cdd(
    train: pd.DataFrame,
    test: pd.DataFrame,
) -> np.ndarray:
    """Use only the training-period weather summary for held-out days."""
    return np.full(len(test), float(train["cdd"].mean()), dtype=float)


def error_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    if actual.shape != predicted.shape or actual.size == 0:
        raise ValueError("Actual and predicted values must have the same nonzero length.")

    errors = actual - predicted
    return {
        "mae": float(np.mean(np.abs(errors))),
        "rmse": float(np.sqrt(np.mean(errors**2))),
    }


def compare_methods(
    actual: np.ndarray,
    model_prediction: np.ndarray,
    baseline_prediction: np.ndarray,
) -> dict[str, float | int | bool]:
    """Compare paired daily absolute errors with a two-sided Wilcoxon test."""
    actual = np.asarray(actual, dtype=float)
    model_prediction = np.asarray(model_prediction, dtype=float)
    baseline_prediction = np.asarray(baseline_prediction, dtype=float)
    if (
        actual.shape != model_prediction.shape
        or actual.shape != baseline_prediction.shape
        or actual.size == 0
    ):
        raise ValueError("Both methods must have predictions for the same nonzero test days.")

    model_errors = np.abs(actual - model_prediction)
    baseline_errors = np.abs(actual - baseline_prediction)
    paired_differences = model_errors - baseline_errors
    if np.allclose(paired_differences, 0.0, rtol=0.0, atol=1e-12):
        statistic = 0.0
        p_value = 1.0
    else:
        test = wilcoxon(
            model_errors,
            baseline_errors,
            alternative="two-sided",
            zero_method="wilcox",
        )
        statistic = float(test.statistic)
        p_value = float(test.pvalue)

    model_metrics = error_metrics(actual, model_prediction)
    baseline_metrics = error_metrics(actual, baseline_prediction)
    return {
        "model_mae": model_metrics["mae"],
        "model_rmse": model_metrics["rmse"],
        "baseline_mae": baseline_metrics["mae"],
        "baseline_rmse": baseline_metrics["rmse"],
        "wilcoxon_statistic": statistic,
        "wilcoxon_p_value": p_value,
        "significant_at_alpha": p_value < ALPHA,
        "paired_days": int(model_errors.size),
        "nonzero_error_differences": int(
            np.count_nonzero(~np.isclose(paired_differences, 0.0, rtol=0.0, atol=1e-12))
        ),
        "median_model_minus_baseline_absolute_error": float(
            np.median(paired_differences)
        ),
        "mean_model_minus_baseline_absolute_error": float(
            np.mean(paired_differences)
        ),
    }
