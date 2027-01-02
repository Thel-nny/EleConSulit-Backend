"""Aggregate meter-reading deltas into Manila-local days and billing periods."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal

from app.core.clock import MANILA, as_utc
from app.models import MeterReading, ReadingStatus

ZERO_KWH = Decimal("0.000")


@dataclass(frozen=True)
class UsageInterval:
    previous_captured_at: datetime
    captured_at: datetime
    consumption_kwh: Decimal

    @property
    def manila_date(self) -> date:
        return self.captured_at.astimezone(MANILA).date()


@dataclass(frozen=True)
class UsageAggregation:
    intervals: tuple[UsageInterval, ...]
    daily_kwh: dict[date, Decimal]

    def billing_cycle_kwh(self, start_date: date, end_date: date) -> Decimal:
        """Sum intervals ending within the inclusive Manila-local date range."""
        if end_date < start_date:
            raise ValueError("Billing cycle end date must not be before its start date")
        return sum(
            (
                interval.consumption_kwh
                for interval in self.intervals
                if start_date <= interval.manila_date <= end_date
            ),
            ZERO_KWH,
        )


def aggregate_usage(
    readings: Iterable[MeterReading],
    initial_reading_kwh: Decimal,
    initial_reading_date: date,
) -> UsageAggregation:
    """Recalculate intervals from accepted readings in capture-time order.

    Each interval is assigned to the Manila-local date of its ending reading.
    """
    eligible = sorted(
        (
            reading
            for reading in readings
            if reading.status == ReadingStatus.ACCEPTED and reading.reading_kwh is not None
        ),
        key=lambda reading: as_utc(reading.captured_at),
    )

    previous_kwh = initial_reading_kwh
    previous_at = datetime.combine(
        initial_reading_date, time.min, MANILA
    ).astimezone(timezone.utc)
    intervals: list[UsageInterval] = []
    daily_kwh: dict[date, Decimal] = {}

    for reading in eligible:
        captured_at = as_utc(reading.captured_at)
        consumption_kwh = reading.reading_kwh - previous_kwh
        interval = UsageInterval(previous_at, captured_at, consumption_kwh)
        intervals.append(interval)
        daily_kwh[interval.manila_date] = (
            daily_kwh.get(interval.manila_date, ZERO_KWH) + consumption_kwh
        )
        previous_kwh = reading.reading_kwh
        previous_at = captured_at

    return UsageAggregation(tuple(intervals), daily_kwh)
