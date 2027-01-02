from datetime import date, datetime, timezone
from decimal import Decimal
import uuid

from app.models import MeterReading, ReadingSource, ReadingStatus
from app.services.usage import aggregate_usage

INITIAL_DATE = date(2026, 1, 1)


def reading(captured_at: datetime, value: str, status=ReadingStatus.ACCEPTED) -> MeterReading:
    return MeterReading(
        submeter_id=uuid.uuid4(),
        source=ReadingSource.DEVICE,
        reading_kwh=Decimal(value),
        status=status,
        captured_at=captured_at,
    )


def test_usage_is_chronological_manila_daily_and_billing_cycle_and_excludes_flagged():
    first = reading(datetime(2026, 1, 1, 15, 59, tzinfo=timezone.utc), "11.000")
    equal = reading(datetime(2026, 1, 1, 16, 0, tzinfo=timezone.utc), "11.000")
    flagged = reading(
        datetime(2026, 1, 2, 9, 0, tzinfo=timezone.utc),
        "999.000",
        ReadingStatus.FLAGGED,
    )
    last = reading(datetime(2026, 1, 2, 8, 0, tzinfo=timezone.utc), "13.000")

    usage = aggregate_usage(
        [last, flagged, equal, first],
        Decimal("10.000"),
        INITIAL_DATE,
    )

    assert [interval.consumption_kwh for interval in usage.intervals] == [
        Decimal("1.000"),
        Decimal("0.000"),
        Decimal("2.000"),
    ]
    assert usage.daily_kwh == {
        date(2026, 1, 1): Decimal("1.000"),
        date(2026, 1, 2): Decimal("2.000"),
    }
    assert usage.billing_cycle_kwh(date(2026, 1, 2), date(2026, 1, 2)) == Decimal("2.000")


def test_equal_successive_readings_produce_zero_usage():
    usage = aggregate_usage(
        [
            reading(datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc), "10.000"),
            reading(datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc), "10.000"),
        ],
        Decimal("10.000"),
        INITIAL_DATE,
    )

    assert [interval.consumption_kwh for interval in usage.intervals] == [
        Decimal("0.000"),
        Decimal("0.000"),
    ]
    assert usage.daily_kwh[INITIAL_DATE] == Decimal("0.000")
