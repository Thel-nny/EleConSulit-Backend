import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

# Decimal fields are sent as JSON strings ("123.450"), never floats, so peso and
# kWh amounts are not rounded by the app. Datetimes are ISO 8601 in UTC.


class UnitOut(BaseModel):
    id: uuid.UUID
    name: str
    property_id: uuid.UUID
    property_name: str


class ForecastOut(BaseModel):
    status: Literal["ready", "insufficient_data"]
    # All three are null when status is "insufficient_data".
    mean_php: Decimal | None
    lower_php: Decimal | None
    upper_php: Decimal | None
    period_end: date | None


class UnitSummary(BaseModel):
    unit_id: uuid.UUID
    # From the latest ACCEPTED reading only; flagged/pending readings never appear here.
    cumulative_kwh: Decimal | None
    # Null when there is no accepted reading yet today (Manila time).
    consumption_today_kwh: Decimal | None
    reading_at: datetime | None
    # "fresh": latest accepted reading is recent. "stale": it is older than the
    # staleness limit (show "last valid reading at ..."). "none": no accepted reading yet.
    reading_status: Literal["fresh", "stale", "none"]
    # True when a newer reading exists that is still pending or flagged for review.
    has_pending_review: bool
    forecast: ForecastOut


class PropertyOut(BaseModel):
    id: uuid.UUID
    name: str
    address: str
    room_count: int
    utility_provider: str
    cutoff_day: int | None


class ReadingOut(BaseModel):
    id: uuid.UUID
    captured_at: datetime
    reading_kwh: Decimal | None
    # Tenants only ever get ACCEPTED readings. Landlords and admins also see the rest
    # (PENDING, FLAGGED, REJECTED) for review.
    status: str
    source: str


class ReadingsPage(BaseModel):
    unit_id: uuid.UUID
    # The dates actually returned (Manila calendar days, inclusive). They can be narrower
    # than asked: a tenant never gets readings from before their tenancy started.
    from_date: date
    to_date: date
    readings: list[ReadingOut]
