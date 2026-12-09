"""Storing a meter reading uploaded by a device: the ingestion data contract.

The HTTPS endpoint that receives the upload is CAP-81. It must:

1. Read the image bytes, check the size and that they decode as a JPEG.
2. Call verify_image(bytes, declared_sha256): the digest the device sent must
   match the bytes that arrived.
3. Store the bytes durably (private storage, never a public URL) before going on.
   A retry must point at the same stored object.
4. Call record_device_reading(db, upload, now), then db.commit(), and only then
   reply 2xx to the device. Never acknowledge a reading that is not committed.
5. On IngestError, roll back and reply with error.status_code. On any other
   database error, roll back and reply 5xx so the device retries.

What record_device_reading guarantees, inside one transaction:

- The device is identified by the hash of its key; a revoked key or an unpaired
  device is refused.
- captured_at must be within FRESHNESS of the server clock, so an old capture
  cannot be sent again later. (Offline buffered uploads need their own rules; see
  CAP-44. They are not accepted here.)
- The device row is locked (SELECT ... FOR UPDATE), so two uploads from the same
  device are handled one at a time.
- The same nonce sent again with the same image and capture time returns the
  reading already stored (created=False). The device can retry safely and only
  one reading is stored.
- The same nonce with a different image or time is refused. So is a nonce that
  is not larger than the last one accepted (a replay).
- The device's last_nonce moves forward in the same transaction as the insert. If
  the transaction fails, both roll back, and the nonce can be used again.

The reading is stored PENDING with no kWh. OCR fills it in later. The device key
here is a shared secret sent with each upload; only its SHA-256 is stored.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.models import Device, MeterReading, ReadingSource, ReadingStatus

# How far captured_at may be from the server clock, either way.
FRESHNESS = timedelta(seconds=300)

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class IngestError(Exception):
    """The upload is refused. status_code is the HTTP status the endpoint returns."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


@dataclass(frozen=True)
class DeviceUpload:
    device_key: str  # the device's secret key, as sent by the device
    nonce: int  # the device's upload counter; strictly increasing
    captured_at: datetime  # when the device took the photo (device clock)
    image_sha256: str  # lowercase hex SHA-256 of the image bytes
    image_path: str  # where the bytes are already stored


@dataclass(frozen=True)
class IngestResult:
    reading: MeterReading
    created: bool  # False when this was a retry of an upload already stored


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_image(data: bytes, declared_sha256: str) -> None:
    """Refuse the upload if the bytes are not the ones the device described."""
    if not hmac.compare_digest(sha256_hex(data), declared_sha256.lower()):
        raise IngestError(400, "Image digest does not match")


def record_device_reading(db: Session, upload: DeviceUpload, now: datetime) -> IngestResult:
    """Store one device upload. Does not commit: the caller commits, then acknowledges."""
    if not _SHA256_HEX.fullmatch(upload.image_sha256):
        raise IngestError(400, "image_sha256 must be 64 lowercase hex characters")
    if upload.nonce <= 0:
        raise IngestError(400, "nonce must be a positive integer")
    if not upload.image_path:
        raise IngestError(400, "image_path is required")

    # Lock the device row so uploads from one device are handled one at a time.
    key_hash = sha256_hex(upload.device_key.encode())
    device = db.scalar(select(Device).where(Device.device_key_hash == key_hash).with_for_update())
    if device is None or device.key_revoked_at is not None:
        raise IngestError(401, "Unknown or revoked device")
    if device.submeter_id is None:
        raise IngestError(409, "Device is not paired to a submeter")

    captured_at = as_utc(upload.captured_at)
    if abs(as_utc(now) - captured_at) > FRESHNESS:
        raise IngestError(400, "captured_at is too far from server time")

    existing = db.scalar(
        select(MeterReading).where(
            MeterReading.device_id == device.device_id, MeterReading.nonce == upload.nonce
        )
    )
    if existing is not None:
        same = existing.image_sha256 == upload.image_sha256 and as_utc(existing.captured_at) == captured_at
        if same:
            return IngestResult(reading=existing, created=False)
        raise IngestError(409, "Nonce already used for a different upload")

    if upload.nonce <= device.last_nonce:
        raise IngestError(409, "Nonce is not newer than the last upload")

    reading = MeterReading(
        submeter_id=device.submeter_id,
        device_id=device.device_id,
        source=ReadingSource.DEVICE,
        status=ReadingStatus.PENDING,
        reading_kwh=None,
        captured_at=captured_at,
        image_path=upload.image_path,
        image_sha256=upload.image_sha256,
        nonce=upload.nonce,
    )
    device.last_nonce = upload.nonce
    device.last_seen_at = now
    db.add(reading)
    db.flush()
    return IngestResult(reading=reading, created=True)
