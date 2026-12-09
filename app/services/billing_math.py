"""Peso arithmetic for bills. Decimal only: never float, or centavos drift.

The rounding here matches Postgres round(numeric, n), which rounds halves away from
zero. Amounts are never negative, so that is ROUND_HALF_UP. The bills table
checks electricity_charge with the same formula (migration 7f2c9e4b1a60), so a
bill computed here always passes, and one computed differently is rejected.
"""

from decimal import ROUND_HALF_UP, Decimal

CENTAVO = Decimal("0.01")
RATE_PLACES = Decimal("0.0001")  # utility_rates.rate_per_kwh and bills.rate_per_kwh keep 4 decimals


def electricity_charge(total_kwh: Decimal, rate_per_kwh: Decimal) -> Decimal:
    """kWh used x rate, rounded to the centavo. Example: 80 x 14.2537 = 1140.296 -> 1140.30."""
    return (Decimal(total_kwh) * Decimal(rate_per_kwh)).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def effective_rate(main_bill_amount: Decimal, main_meter_kwh: Decimal) -> Decimal | None:
    """The property's real rate: main bill amount / main-meter kWh, to 4 decimals.

    Returns None when the main meter shows 0 kWh: there is no rate to derive, and
    the caller falls back to the admin's utility rate instead of dividing by zero.
    """
    kwh = Decimal(main_meter_kwh)
    if kwh <= 0:
        return None
    return (Decimal(main_bill_amount) / kwh).quantize(RATE_PLACES, rounding=ROUND_HALF_UP)
