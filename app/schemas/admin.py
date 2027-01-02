import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# Decimals are sent as JSON strings, datetimes as ISO 8601 in UTC (same as units.py).


class PreviousReading(BaseModel):
    reading_kwh: Decimal
    captured_at: datetime


class AdminReadingOut(BaseModel):
    id: uuid.UUID
    status: str
    source: str
    reading_kwh: Decimal | None  # the OCR value; null when OCR read nothing
    ocr_confidence: Decimal | None
    flag_reason: str | None
    captured_at: datetime
    received_at: datetime
    unit_id: uuid.UUID
    unit_name: str
    property_name: str
    device_serial: str | None
    meter_digits: int | None
    has_image: bool
    previous_valid: PreviousReading | None  # latest ACCEPTED reading captured before this one


class HistoryEntry(BaseModel):
    id: uuid.UUID
    status: str
    reading_kwh: Decimal | None
    captured_at: datetime


class AdminReadingDetail(AdminReadingOut):
    history: list[HistoryEntry]  # newest first, up to and including this reading


class ReviewIn(BaseModel):
    decision: Literal["APPROVE", "CORRECT", "REJECT"]
    reason: str = Field(min_length=1, max_length=255)
    corrected_kwh: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=3)

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a reason for this decision")
        return value


class ReviewOut(BaseModel):
    reading: AdminReadingOut
    audit_log_id: uuid.UUID


class RateOut(BaseModel):
    id: uuid.UUID
    provider: str
    rate_per_kwh: Decimal
    effective_from: date
    effective_to: date | None
    updated_by_email: str
    created_at: datetime


class RateIn(BaseModel):
    provider: str = Field(min_length=1, max_length=80)
    rate_per_kwh: Decimal = Field(gt=0, max_digits=12, decimal_places=4)
    effective_from: date
    reason: str | None = Field(default=None, max_length=255)


class AuditLogOut(BaseModel):
    id: uuid.UUID
    action: str
    entity_type: str
    entity_id: uuid.UUID
    user_email: str | None  # null for actions done by the system
    old_value: dict[str, Any] | None
    new_value: dict[str, Any] | None
    reason: str | None
    created_at: datetime


class AdminDeviceOut(BaseModel):
    id: uuid.UUID
    serial_number: str
    unit_id: uuid.UUID | None  # null while unpaired
    unit_name: str | None
    property_name: str | None
    firmware_version: str | None
    key_revoked: bool
    last_seen_at: datetime | None  # last heartbeat or upload
    last_upload_at: datetime | None  # received_at of its newest reading
    connection_state: Literal["ONLINE", "MISSING_UPLOADS", "OFFLINE"]
    # From the newest heartbeat only; null when the device has not reported it.
    battery_pct: int | None
    board_temp_c: Decimal | None
    wifi_rssi: int | None
    telemetry_at: datetime | None  # when that heartbeat was received
    open_alerts: int


class DeviceIn(BaseModel):
    serial_number: str = Field(min_length=1, max_length=60)
    firmware_version: str | None = Field(default=None, max_length=20)

    @field_validator("serial_number")
    @classmethod
    def serial_not_blank(cls, value: str) -> str:
        # One case, so esp-0001 and ESP-0001 can't become two devices with two keys.
        value = value.strip().upper()
        if not value:
            raise ValueError("Enter the device's serial number")
        return value


class DeviceCreatedOut(AdminDeviceOut):
    device_key: str  # shown only in this response; load it onto the ESP32


class BindIn(BaseModel):
    unit_id: uuid.UUID


class DeviceReasonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=255)

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a reason")
        return value


class AlertOut(BaseModel):
    id: uuid.UUID
    alert_type: str
    severity: str
    message: str
    details: dict[str, Any] | None
    device_id: uuid.UUID
    device_serial: str
    # Where the device was installed when the alert opened; null if it was unpaired.
    unit_id: uuid.UUID | None
    unit_name: str | None
    property_id: uuid.UUID | None
    property_name: str | None
    opened_at: datetime
    resolved_at: datetime | None
    resolved_by_email: str | None  # null when resolved by the system


class HeartbeatOut(BaseModel):
    received_at: datetime
    reported_at: datetime | None
    battery_pct: int | None
    board_temp_c: Decimal | None
    wifi_rssi: int | None
    firmware_version: str | None


class UploadReceipt(BaseModel):
    reading_id: uuid.UUID
    captured_at: datetime
    received_at: datetime
    status: str


class AlertDetail(AlertOut):
    device: AdminDeviceOut  # the device as it is now
    heartbeats: list[HeartbeatOut]  # newest first, up to 12
    last_upload: UploadReceipt | None  # null when the device never uploaded
    # "stale" after 60 minutes, "none" when nothing was ever received.
    telemetry_status: Literal["fresh", "stale", "none"]
    upload_status: Literal["fresh", "stale", "none"]
    missing_values: list[str]  # telemetry fields the newest heartbeat did not include


class AdminUnitOut(BaseModel):
    unit_id: uuid.UUID
    unit_name: str
    property_id: uuid.UUID
    property_name: str
    has_submeter: bool  # a device can only be paired with a unit that has one
    device_id: uuid.UUID | None  # the device paired with it, if any
    device_serial: str | None
