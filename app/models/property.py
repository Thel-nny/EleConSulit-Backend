import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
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

from app.db import Base


class Property(Base):
    __tablename__ = "properties"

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


class Room(Base):
    """A rentable unit. The API calls it a "unit" (/v1/units/{id})."""

    __tablename__ = "rooms"
    __table_args__ = (UniqueConstraint("property_id", "name"),)

    room_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("properties.property_id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(60))
    # The QR sticker on the room's submeter. Only the HMAC of the code is stored.
    # The sticker only says WHICH room; a tenant still needs the landlord's approval
    # (JoinRequest) to get access. Replacing the code makes the old sticker useless.
    join_code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    join_code_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    property: Mapped[Property] = relationship(back_populates="rooms")
    submeter: Mapped["Submeter | None"] = relationship(back_populates="room", uselist=False)


class MeterType(str, enum.Enum):
    DIGITAL_WHEEL = "DIGITAL_WHEEL"
    STATIC_DISPLAY = "STATIC_DISPLAY"


class Submeter(Base):
    __tablename__ = "submeters"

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


class TenantAssignment(Base):
    """A tenant living in a room. Active while start_date <= today <= end_date (or no end)."""

    __tablename__ = "tenant_assignments"

    assignment_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), index=True
    )
    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.room_id", ondelete="CASCADE"), index=True
    )
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CapacitySubscription(Base):
    """One extra property, or one extra room in a specific property."""
    __tablename__ = "capacity_subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    landlord_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.user_id"), index=True)
    property_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("properties.property_id", ondelete="CASCADE"))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.user_id"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
