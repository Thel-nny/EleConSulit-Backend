import numpy as np
import pandas as pd
import pytest

from scripts.run_bayesian_dataset import (
    compare_methods,
    daily_average_baseline,
    heldout_weather_cdd,
    split_held_out_cycles,
)


def test_heldout_split_includes_two_completed_calendar_cycles():
    daily = pd.DataFrame(
        {"kWh": 1.0, "cdd": 0.0},
        index=pd.date_range("2018-06-01", "2018-12-31", freq="D"),
    )

    train, test, cycles = split_held_out_cycles(daily)

    assert train.index.max() < test.index.min()
    assert cycles == [pd.Period("2018-11", freq="M"), pd.Period("2018-12", freq="M")]


def test_heldout_split_rejects_fewer_than_two_completed_cycles():
    daily = pd.DataFrame(
        {"kWh": 1.0, "cdd": 0.0},
        index=pd.date_range("2018-06-01", "2018-10-31", freq="D"),
    )

    with pytest.raises(ValueError, match="at least two completed"):
        split_held_out_cycles(daily)


def test_heldout_weather_uses_training_only_average():
    train = pd.DataFrame({"cdd": [0.0, 2.0]})
    test = pd.DataFrame({"cdd": [100.0, 200.0, 300.0]})

    assert heldout_weather_cdd(train, test).tolist() == [1.0, 1.0, 1.0]


def test_daily_average_baseline_uses_training_consumption_only():
    training_consumption = np.array([1.0, 3.0])
    test_days = 3

    assert daily_average_baseline(training_consumption, test_days).tolist() == [
        2.0,
        2.0,
        2.0,
    ]


def test_comparison_reports_paired_errors_and_handles_all_ties():
    actual = np.array([10.0, 10.0, 10.0, 10.0])
    model = np.array([9.0, 9.0, 9.0, 9.0])
    baseline = np.array([8.0, 8.0, 8.0, 8.0])

    comparison = compare_methods(actual, model, baseline)

    assert comparison["model_mae"] == 1.0
    assert comparison["model_rmse"] == 1.0
    assert comparison["baseline_mae"] == 2.0
    assert comparison["baseline_rmse"] == 2.0
    assert comparison["paired_days"] == 4
    assert comparison["nonzero_error_differences"] == 4
    assert comparison["significant_at_alpha"] is False

    tied = compare_methods(actual, model, model)
    assert tied["wilcoxon_p_value"] == 1.0
    assert tied["nonzero_error_differences"] == 0


def test_wilcoxon_comparison_applies_alpha_point_zero_five():
    actual = np.full(6, 10.0)
    model = np.full(6, 9.0)
    baseline = np.full(6, 8.0)

    comparison = compare_methods(actual, model, baseline)

    assert comparison["wilcoxon_p_value"] < 0.05
    assert comparison["significant_at_alpha"] is True
