import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UpdatedAtMixin


class ReadingSource(str, enum.Enum):
    DEVICE = "DEVICE"  # ESP32-S3-CAM upload
    FALLBACK_PHOTO = "FALLBACK_PHOTO"  # landlord's phone photo when the device is down
    MANUAL = "MANUAL"  # landlord typed it in (audit-logged)


class ReadingStatus(str, enum.Enum):
    PENDING = "PENDING"  # received, OCR/validation not finished
    ACCEPTED = "ACCEPTED"  # passed all validation rules (or approved on review)
    FLAGGED = "FLAGGED"  # failed a rule; waiting for landlord/admin review
    REJECTED = "REJECTED"  # reviewed and discarded


class MeterReading(UpdatedAtMixin, Base):
    """One meter value, from a device upload, a fallback phone photo, or manual entry.

    A reading is stored as PENDING with reading_kwh NULL as soon as the upload
    arrives; OCR fills reading_kwh in later. Only ACCEPTED readings count toward
    consumption, summaries and bills, so an ACCEPTED reading must have a value.

    Device uploads also store their nonce (the device's upload counter) and the
    SHA-256 of the image bytes. Together they make a retried upload idempotent; see
    app/services/ingestion.py. On Postgres, a trigger (migration 7f2c9e4b1a60) checks
    that device_id is the device currently on submeter_id when the reading is stored.
    """

    __tablename__ = "meter_readings"
    __table_args__ = (
        # A re-sent upload must not create a second reading (risk R3.7.31).
        UniqueConstraint("submeter_id", "captured_at"),
        # A device never uses the same nonce twice.
        UniqueConstraint("device_id", "nonce"),
        Index("ix_meter_readings_submeter_status_captured", "submeter_id", "status", "captured_at"),
        CheckConstraint("status <> 'ACCEPTED' OR reading_kwh IS NOT NULL", name="accepted_has_kwh"),
        CheckConstraint(
            "status <> 'FLAGGED' OR (flag_reason IS NOT NULL AND trim(flag_reason) <> '')",
            name="flagged_has_reason",
        ),
        CheckConstraint("reading_kwh IS NULL OR reading_kwh >= 0", name="kwh_not_negative"),
        # Tesseract scale, 0-100 (compared with settings.ocr_confidence_threshold).
        CheckConstraint(
            "ocr_confidence IS NULL OR ocr_confidence BETWEEN 0 AND 100", name="ocr_confidence_range"
        ),
        CheckConstraint("nonce IS NULL OR nonce > 0", name="nonce_positive"),
        # Postgres also checks it is lowercase hex (migration 7f2c9e4b1a60).
        CheckConstraint("image_sha256 IS NULL OR length(image_sha256) = 64", name="image_sha256_length"),
    )

    reading_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    submeter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("submeters.submeter_id", ondelete="CASCADE")
    )
    # Null for fallback-photo and manual readings. SET NULL keeps the reading if a device is deleted.
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.device_id", ondelete="SET NULL"), index=True
    )
    source: Mapped[ReadingSource] = mapped_column(
        Enum(ReadingSource, native_enum=False, length=20, create_constraint=True, name="reading_source")
    )
    reading_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))  # null if OCR failed
    ocr_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    status: Mapped[ReadingStatus] = mapped_column(
        Enum(ReadingStatus, native_enum=False, length=20, create_constraint=True, name="reading_status"),
        default=ReadingStatus.PENDING,
    )
    flag_reason: Mapped[str | None] = mapped_column(String(255))
    image_path: Mapped[str | None] = mapped_column(String(255))
    # SHA-256 hex of the stored image bytes. Null for manual entries.
    image_sha256: Mapped[str | None] = mapped_column(String(64))
    # Device upload counter. Null for fallback-photo and manual readings.
    nonce: Mapped[int | None] = mapped_column(BigInteger)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # device/phone clock
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )  # server clock (R3.7.14)


class ForecastStatus(str, enum.Enum):
    READY = "READY"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class Forecast(UpdatedAtMixin, Base):
    """Month-end bill estimate. Written by the forecasting job (placeholder in Sprint 1)."""

    __tablename__ = "forecasts"
    __table_args__ = (
        Index("ix_forecasts_submeter_generated", "submeter_id", "generated_at"),
        CheckConstraint("period_end >= period_start", name="period_order"),
        CheckConstraint(
            "(consumption_to_date_kwh IS NULL OR consumption_to_date_kwh >= 0)"
            " AND (projected_kwh IS NULL OR projected_kwh >= 0)",
            name="kwh_not_negative",
        ),
        CheckConstraint(
            "projected_cost_low IS NULL OR projected_cost_mean IS NULL OR projected_cost_high IS NULL"
            " OR (projected_cost_low >= 0 AND projected_cost_low <= projected_cost_mean"
            " AND projected_cost_mean <= projected_cost_high)",
            name="cost_range_ordered",
        ),
        # A READY forecast is shown as a range, so all three amounts must be there.
        CheckConstraint(
            "status <> 'READY' OR (projected_cost_low IS NOT NULL AND projected_cost_mean IS NOT NULL"
            " AND projected_cost_high IS NOT NULL)",
            name="ready_has_range",
        ),
    )

    forecast_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    submeter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("submeters.submeter_id", ondelete="CASCADE")
    )
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    status: Mapped[ForecastStatus] = mapped_column(
        Enum(ForecastStatus, native_enum=False, length=20, create_constraint=True, name="forecast_status")
    )
    consumption_to_date_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    projected_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    # Always shown as a range in the app, never as a single final amount.
    projected_cost_mean: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    projected_cost_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    projected_cost_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
