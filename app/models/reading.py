import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ReadingSource(str, enum.Enum):
    DEVICE = "DEVICE"  # ESP32-S3-CAM upload
    FALLBACK_PHOTO = "FALLBACK_PHOTO"  # landlord's phone photo when the device is down
    MANUAL = "MANUAL"  # landlord typed it in (audit-logged)


class ReadingStatus(str, enum.Enum):
    PENDING = "PENDING"  # received, OCR/validation not finished
    ACCEPTED = "ACCEPTED"  # passed all validation rules (or approved on review)
    FLAGGED = "FLAGGED"  # failed a rule; waiting for landlord/admin review
    REJECTED = "REJECTED"  # reviewed and discarded


class MeterReading(Base):
    __tablename__ = "meter_readings"
    __table_args__ = (
        # A re-sent upload must not create a second reading (risk R3.7.31).
        UniqueConstraint("submeter_id", "captured_at"),
        Index("ix_meter_readings_submeter_status_captured", "submeter_id", "status", "captured_at"),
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
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # device/phone clock
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )  # server clock (R3.7.14)


class ForecastStatus(str, enum.Enum):
    READY = "READY"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class Forecast(Base):
    """Month-end bill estimate. Written by the forecasting job (placeholder in Sprint 1)."""

    __tablename__ = "forecasts"
    __table_args__ = (
        UniqueConstraint(
            "submeter_id",
            "period_start",
            "period_end",
            name="uq_forecasts_submeter_period",
        ),
        Index("ix_forecasts_submeter_generated", "submeter_id", "generated_at"),
    )

    forecast_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    submeter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("submeters.submeter_id", ondelete="CASCADE")
    )
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    visibility_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[ForecastStatus] = mapped_column(
        Enum(ForecastStatus, native_enum=False, length=20, create_constraint=True, name="forecast_status")
    )
    consumption_to_date_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    projected_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    projected_total_lower_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    projected_total_upper_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    daily_average_baseline_remaining_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    daily_average_baseline_total_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    weather_fallback_days: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    # Always shown as a range in the app, never as a single final amount.
    projected_cost_mean: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    projected_cost_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    projected_cost_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
