import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UpdatedAtMixin


class Device(UpdatedAtMixin, Base):
    """An ESP32-S3-CAM unit mounted on a submeter.

    Each device has its own key (manuscript Section 3.5.7). Only a hash of the key
    is stored. Revoking sets key_revoked_at; issuing a new key replaces the hash.
    The device_id never changes, so its readings stay linked across key changes.
    Pairing (QR claim with expiry) is designed in the pairing ticket.

    last_nonce is the highest upload counter accepted from this device. A new upload
    must carry a larger nonce, so a captured request cannot be replayed. It only
    moves forward in the same transaction that stores the reading (see
    app/services/ingestion.py), so a failed upload does not use up its nonce.
    """

    __tablename__ = "devices"
    __table_args__ = (
        # Postgres also checks it is lowercase hex (migration 7f2c9e4b1a60).
        CheckConstraint("length(device_key_hash) = 64", name="key_hash_is_sha256"),
        CheckConstraint("last_nonce >= 0", name="last_nonce_not_negative"),
    )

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
    last_nonce: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
