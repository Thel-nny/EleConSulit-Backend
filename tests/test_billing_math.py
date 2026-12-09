"""CAP-80: peso rounding with known fixtures, and no division by zero."""

from decimal import Decimal

import pytest

from app.services.billing_math import effective_rate, electricity_charge

D = Decimal


@pytest.mark.parametrize(
    "kwh, rate, expected",
    [
        ("80", "14.2537", "1140.30"),  # 1140.296
        ("1", "0.005", "0.01"),  # exactly half a centavo rounds up
        ("1", "0.0049", "0.00"),
        ("5", "0.0050", "0.03"),  # 0.025 -> 0.03 (banker's rounding would give 0.02)
        ("0", "14.2537", "0.00"),
        ("123.456", "12.3456", "1524.14"),  # 1524.1383...
    ],
)
def test_electricity_charge_rounds_half_up_to_the_centavo(kwh, rate, expected):
    result = electricity_charge(D(kwh), D(rate))
    assert result == D(expected)
    assert result.as_tuple().exponent == -2  # always exactly two decimals


def test_effective_rate_is_main_bill_over_main_meter_kwh():
    assert effective_rate(D("15000.00"), D("1052.3")) == D("14.2545")


def test_effective_rate_is_none_when_main_meter_shows_zero():
    assert effective_rate(D("500.00"), D("0")) is None
