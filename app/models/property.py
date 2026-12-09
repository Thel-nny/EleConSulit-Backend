import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, UpdatedAtMixin


class Property(UpdatedAtMixin, Base):
    __tablename__ = "properties"
    __table_args__ = (
        CheckConstraint("cutoff_day IS NULL OR cutoff_day BETWEEN 1 AND 31", name="cutoff_day_range"),
    )

    property_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    landlord_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(255))
    contact_number: Mapped[str | None] = mapped_column(String(20))
    utility_provider: Mapped[str] = mapped_column(String(80), default="MORE Power")
    cutoff_day: Mapped[int | None] = mapped_column(SmallInteger)  # day of month bills are cut
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))  # for weather data
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    rooms: Mapped[list["Room"]] = relationship(back_populates="property")


class Room(UpdatedAtMixin, Base):
    """A rentable unit. The API calls it a "unit" (/v1/units/{id})."""

    __tablename__ = "rooms"
    __table_args__ = (UniqueConstraint("property_id", "name"),)

    room_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("properties.property_id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    property: Mapped[Property] = relationship(back_populates="rooms")
    submeter: Mapped["Submeter | None"] = relationship(back_populates="room", uselist=False)


class MeterType(str, enum.Enum):
    DIGITAL_WHEEL = "DIGITAL_WHEEL"
    STATIC_DISPLAY = "STATIC_DISPLAY"


class Submeter(UpdatedAtMixin, Base):
    __tablename__ = "submeters"
    __table_args__ = (
        CheckConstraint("num_digits > 0", name="num_digits_positive"),
        CheckConstraint("decimal_places >= 0 AND decimal_places < num_digits", name="decimal_places_range"),
        CheckConstraint("max_load_kw > 0", name="max_load_positive"),
        CheckConstraint("initial_reading_kwh >= 0", name="initial_reading_not_negative"),
    )

    submeter_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.room_id", ondelete="CASCADE"), unique=True
    )
    serial_number: Mapped[str | None] = mapped_column(String(60))
    meter_type: Mapped[MeterType] = mapped_column(
        Enum(MeterType, native_enum=False, length=20, create_constraint=True, name="meter_type")
    )
    # Used by reading validation rules 1 and 3 (manuscript Section 3.7.2).
    num_digits: Mapped[int] = mapped_column(SmallInteger)
    decimal_places: Mapped[int] = mapped_column(SmallInteger, default=0)
    max_load_kw: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    initial_reading_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    initial_reading_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    room: Mapped[Room] = relationship(back_populates="submeter")


class TenantAssignment(UpdatedAtMixin, Base):
    """A tenant living in a room. Active while start_date <= today <= end_date (or no end).

    end_date is the tenant's last day (inclusive). On Postgres, migration 7f2c9e4b1a60
    rejects two assignments for the same room whose [start_date, end_date] ranges
    overlap, so a room has at most one tenant on any day. Back-to-back stays (one ends
    31 Jan, the next starts 1 Feb) are allowed.
    """

    __tablename__ = "tenant_assignments"
    __table_args__ = (
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="end_not_before_start"),
    )

    assignment_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), index=True
    )
    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.room_id", ondelete="CASCADE"), index=True
    )
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
