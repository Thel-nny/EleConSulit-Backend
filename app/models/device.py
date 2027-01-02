import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

JsonB = JSON().with_variant(JSONB(), "postgresql")


class Device(Base):
    """An ESP32-S3-CAM unit mounted on a submeter.

    Each device has its own key (manuscript Section 3.5.7). Only a hash of the key
    is stored. Revoking sets key_revoked_at; issuing a new key replaces the hash.
    The device_id never changes, so its readings stay linked across key changes.
    Pairing (QR claim with expiry) is designed in the pairing ticket.
    """

    __tablename__ = "devices"

    device_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # One device per submeter. Null while unpaired or after it is removed.
    submeter_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("submeters.submeter_id", ondelete="SET NULL"), unique=True
    )
    serial_number: Mapped[str] = mapped_column(String(60), unique=True)
    # SHA-256 hex digest of the device's random key (64 chars).
    device_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    key_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Photo taken at installation, compared against new images for the tamper check.
    reference_image_url: Mapped[str | None] = mapped_column(String(255))
    firmware_version: Mapped[str | None] = mapped_column(String(20))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DeviceHeartbeat(Base):
    """Telemetry a device reports on its own, separate from meter readings.

    Values the device did not send stay null; nothing is filled in or guessed.
    """

    __tablename__ = "device_heartbeats"
    __table_args__ = (Index("ix_device_heartbeats_device_received", "device_id", "received_at"),)

    heartbeat_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.device_id", ondelete="CASCADE"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # server clock
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # device clock
    battery_pct: Mapped[int | None] = mapped_column(SmallInteger)
    board_temp_c: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    wifi_rssi: Mapped[int | None] = mapped_column(SmallInteger)  # dBm, e.g. -67
    firmware_version: Mapped[str | None] = mapped_column(String(20))


class AlertType(str, enum.Enum):
    THERMAL = "THERMAL"  # board too hot
    ALIGNMENT = "ALIGNMENT"  # camera no longer frames the meter display
    TAMPER = "TAMPER"  # image differs from the installation reference
    MISSING_UPLOADS = "MISSING_UPLOADS"
    OFFLINE = "OFFLINE"


class AlertSeverity(str, enum.Enum):
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class DeviceAlert(Base):
    """A problem with a device, open until resolved.

    room_id and property_id are where the device was installed when the alert opened,
    so moving the device later does not move its old alerts.
    """

    __tablename__ = "device_alerts"
    __table_args__ = (
        # At most one open alert of each type per device.
        Index(
            "uq_device_alerts_open",
            "device_id",
            "alert_type",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
            sqlite_where=text("resolved_at IS NULL"),
        ),
        Index("ix_device_alerts_opened", "opened_at"),
    )

    alert_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.device_id", ondelete="RESTRICT"))
    room_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("rooms.room_id", ondelete="SET NULL"))
    property_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("properties.property_id", ondelete="SET NULL")
    )
    alert_type: Mapped[AlertType] = mapped_column(
        Enum(AlertType, native_enum=False, length=20, create_constraint=True, name="alert_type")
    )
    severity: Mapped[AlertSeverity] = mapped_column(
        Enum(AlertSeverity, native_enum=False, length=20, create_constraint=True, name="alert_severity")
    )
    message: Mapped[str] = mapped_column(String(255))
    # What triggered it, e.g. {"board_temp_c": "78.5"}.
    details: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Null with resolved_at set means the system closed it (e.g. temperature back to normal).
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.user_id", ondelete="RESTRICT"))
