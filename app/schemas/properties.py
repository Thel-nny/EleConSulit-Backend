"""Property, room (unit) and submeter details a landlord maintains, and billing periods.

The landlord is never part of a request body: it is always the signed-in user, so a
property can't be created for, or moved to, someone else. Rooms and submeters are
reached through their property's URL for the same reason.
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.models import MeterType

PropertyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Provider = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
RoomName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
CutoffDay = Annotated[int, Field(ge=1, le=31, description="Day of the month bills are cut; 29-31 mean the last day in short months")]
Latitude = Annotated[Decimal, Field(ge=-90, le=90, max_digits=9, decimal_places=6)]
Longitude = Annotated[Decimal, Field(ge=-180, le=180, max_digits=9, decimal_places=6)]


def _contact(value: str | None) -> str | None:
    """Blank means "no number". Digits, spaces, +, - and brackets only."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > 20 or not all(c.isdigit() or c in "+-() " for c in value):
        raise ValueError("Use digits only, like 0917 123 4567")
    return value


# ---- Property ----------------------------------------------------------------------------


class PropertyIn(BaseModel):
    """POST /v1/properties: registering a property, with its billing settings."""

    name: PropertyName
    address: Address
    contact_number: str | None = None
    utility_provider: Provider = "MORE Power"
    cutoff_day: CutoffDay
    latitude: Latitude | None = None
    longitude: Longitude | None = None

    _check_contact = field_validator("contact_number")(_contact)


class PropertyPatch(BaseModel):
    """PATCH /v1/properties/{id}: only the fields sent are changed."""

    name: PropertyName | None = None
    address: Address | None = None
    contact_number: str | None = None
    utility_provider: Provider | None = None
    cutoff_day: CutoffDay | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None

    _check_contact = field_validator("contact_number")(_contact)

    @model_validator(mode="after")
    def _required_stay_set(self) -> "PropertyPatch":
        # These can be changed but never cleared: billing needs a provider and a cutoff day.
        for field in ("name", "address", "utility_provider", "cutoff_day"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} can't be empty")
        return self


# ---- Submeter and room -------------------------------------------------------------------


class SubmeterIn(BaseModel):
    """The physical meter in a room. Its digits drive reading validation and billing."""

    serial_number: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    meter_type: MeterType
    num_digits: int = Field(ge=1, le=9, description="Digits on the meter face, decimals included")
    decimal_places: int = Field(default=0, ge=0, le=3)
    max_load_kw: Decimal = Field(gt=0, max_digits=6, decimal_places=2)
    initial_reading_kwh: Decimal = Field(ge=0, max_digits=12, decimal_places=3)
    initial_reading_date: date

    @field_validator("serial_number")
    @classmethod
    def _blank_serial(cls, value: str | None) -> str | None:
        return value or None

    @model_validator(mode="after")
    def _fits_meter(self) -> "SubmeterIn":
        if self.decimal_places >= self.num_digits:
            raise ValueError("decimal_places must be fewer than num_digits")
        whole_digits = self.num_digits - self.decimal_places
        if self.initial_reading_kwh >= Decimal(10) ** whole_digits:
            raise ValueError(f"initial_reading_kwh doesn't fit on a {self.num_digits}-digit meter")
        step = Decimal(1).scaleb(-self.decimal_places)  # 1, 0.1, 0.01 or 0.001
        if self.initial_reading_kwh % step != 0:
            raise ValueError(f"initial_reading_kwh can have at most {self.decimal_places} decimal places")
        return self


class RoomIn(BaseModel):
    """POST /v1/properties/{id}/rooms. The submeter can be added now or later."""

    name: RoomName
    submeter: SubmeterIn | None = None


class RoomPatch(BaseModel):
    name: RoomName


class SubmeterOut(BaseModel):
    id: uuid.UUID
    serial_number: str | None
    meter_type: MeterType
    num_digits: int
    decimal_places: int
    max_load_kw: Decimal
    initial_reading_kwh: Decimal
    initial_reading_date: date
    # Once readings exist, the meter face and starting reading are locked (bills depend on them).
    has_readings: bool


class RoomOut(BaseModel):
    id: uuid.UUID
    property_id: uuid.UUID
    name: str
    submeter: SubmeterOut | None


class PropertyDetail(BaseModel):
    id: uuid.UUID
    name: str
    address: str
    contact_number: str | None
    utility_provider: str
    cutoff_day: int | None
    latitude: Decimal | None
    longitude: Decimal | None
    rooms: list[RoomOut]


# ---- Billing periods ---------------------------------------------------------------------


class BillingPeriodDates(BaseModel):
    start_date: date
    end_date: date


class BillingYearSchedule(BaseModel):
    periods: list[BillingPeriodDates] = Field(min_length=1, max_length=12)


class BillingPeriodOut(BaseModel):
    id: uuid.UUID
    property_id: uuid.UUID
    start_date: date
    end_date: date
    status: Literal["OPEN", "AWAITING_MAIN_BILL", "BILLED"]
    can_manage: bool  # open and has no billing records
    # The provider and rate this period bills with. The rate is the landlord's main-bill
    # rate once entered ("main_bill"), until then the admin's provider rate ("utility_rate").
    # Null when the admin has no rate for the provider on the start date yet.
    provider: str
    rate_per_kwh: Decimal | None
    rate_source: Literal["main_bill", "utility_rate"] | None
    rooms_included: int
    bills_total: int  # current versions only (superseded bills not counted)
    bills_paid: int
    due_date: date | None  # latest due date of its bills, once bills exist
