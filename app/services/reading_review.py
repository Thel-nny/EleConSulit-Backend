import uuid
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings

from app.models import (
    AuditLog,
    Device,
    MeterReading,
    Property,
    ReadingStatus,
    Room,
    Submeter,
    User,
)
from app.schemas.admin import (
    AdminReadingDetail,
    AdminReadingOut,
    HistoryEntry,
    PreviousReading,
    ReviewIn,
)
from app.services.usage_recalculation import recalculate_bills_for_submeter

HISTORY_LENGTH = 10

# Only image files are served, with a type picked by the server, never the stored name.
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

_NEW_STATUS = {
    "APPROVE": ReadingStatus.ACCEPTED,
    "CORRECT": ReadingStatus.ACCEPTED,
    "REJECT": ReadingStatus.REJECTED,
}
_ACTION = {
    "APPROVE": "reading.approved",
    "CORRECT": "reading.corrected",
    "REJECT": "reading.rejected",
}


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reading not found")


def image_file(db: Session, reading_id: uuid.UUID) -> tuple[Path, str]:
    """The reading's cropped meter image on disk and its media type."""
    reading = db.get(MeterReading, reading_id)
    if reading is None:
        raise _not_found()
    missing = HTTPException(status.HTTP_404_NOT_FOUND, detail="This reading has no image")
    if not reading.image_path:
        raise missing
    base = Path(settings.upload_dir).resolve()
    path = (base / reading.image_path).resolve()
    # Refuse any path that would leave the upload folder.
    if base not in path.parents or not path.is_file():
        raise missing
    media_type = IMAGE_TYPES.get(path.suffix.lower())
    if media_type is None:
        raise missing
    return path, media_type


def _kwh_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _previous_valid(db: Session, reading: MeterReading) -> PreviousReading | None:
    prev = db.scalar(
        select(MeterReading)
        .where(
            MeterReading.submeter_id == reading.submeter_id,
            MeterReading.status == ReadingStatus.ACCEPTED,
            MeterReading.captured_at < reading.captured_at,
            MeterReading.reading_kwh.is_not(None),
        )
        .order_by(MeterReading.captured_at.desc())
        .limit(1)
    )
    if prev is None or prev.reading_kwh is None:
        return None
    return PreviousReading(reading_kwh=prev.reading_kwh, captured_at=prev.captured_at)


def to_admin_out(db: Session, reading: MeterReading) -> AdminReadingOut:
    submeter = db.get(Submeter, reading.submeter_id)
    room = db.get(Room, submeter.room_id) if submeter else None
    prop = db.get(Property, room.property_id) if room else None
    device = db.get(Device, reading.device_id) if reading.device_id else None
    assert submeter is not None and room is not None and prop is not None
    return AdminReadingOut(
        id=reading.reading_id,
        status=reading.status.value,
        source=reading.source.value,
        reading_kwh=reading.reading_kwh,
        ocr_confidence=reading.ocr_confidence,
        flag_reason=reading.flag_reason,
        captured_at=reading.captured_at,
        received_at=reading.received_at,
        unit_id=room.room_id,
        unit_name=room.name,
        property_name=prop.name,
        device_serial=device.serial_number if device else None,
        meter_digits=submeter.num_digits,
        has_image=reading.image_path is not None,
        previous_valid=_previous_valid(db, reading),
    )


def list_readings(db: Session, reading_status: ReadingStatus, limit: int) -> list[AdminReadingOut]:
    """Oldest first, so the longest-waiting reading is reviewed first."""
    rows = db.scalars(
        select(MeterReading)
        .where(MeterReading.status == reading_status)
        .order_by(MeterReading.captured_at)
        .limit(limit)
    )
    return [to_admin_out(db, r) for r in rows]


def get_reading_detail(db: Session, reading_id: uuid.UUID) -> AdminReadingDetail:
    reading = db.get(MeterReading, reading_id)
    if reading is None:
        raise _not_found()
    history = db.scalars(
        select(MeterReading)
        .where(
            MeterReading.submeter_id == reading.submeter_id,
            MeterReading.captured_at <= reading.captured_at,
        )
        .order_by(MeterReading.captured_at.desc())
        .limit(HISTORY_LENGTH)
    )
    return AdminReadingDetail(
        **to_admin_out(db, reading).model_dump(),
        history=[
            HistoryEntry(
                id=h.reading_id, status=h.status.value, reading_kwh=h.reading_kwh, captured_at=h.captured_at
            )
            for h in history
        ],
    )


def review_reading(
    db: Session, admin: User, reading_id: uuid.UUID, body: ReviewIn
) -> tuple[MeterReading, AuditLog]:
    """Applies one decision. Does not commit: the caller commits."""
    # Lock the row so two admins cannot review the same reading at once.
    reading = db.scalar(
        select(MeterReading).where(MeterReading.reading_id == reading_id).with_for_update()
    )
    if reading is None:
        raise _not_found()
    if reading.status != ReadingStatus.FLAGGED:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This reading is not waiting for review")
    if body.decision == "APPROVE" and reading.reading_kwh is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="OCR read no value; correct or reject it instead"
        )
    if body.decision == "CORRECT" and body.corrected_kwh is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Enter the corrected kWh value")

    old_value = {
        "status": reading.status.value,
        "reading_kwh": _kwh_text(reading.reading_kwh),
        "flag_reason": reading.flag_reason,
    }
    if body.decision == "CORRECT" and body.corrected_kwh is not None:
        reading.reading_kwh = body.corrected_kwh.quantize(Decimal("0.001"))  # same scale as the column
    reading.status = _NEW_STATUS[body.decision]

    log = AuditLog(
        user_id=admin.user_id,
        action=_ACTION[body.decision],
        entity_type="meter_reading",
        entity_id=reading.reading_id,
        old_value=old_value,
        new_value={"status": reading.status.value, "reading_kwh": _kwh_text(reading.reading_kwh)},
        reason=body.reason,
    )
    db.add(log)
    db.flush()
    if reading.status == ReadingStatus.ACCEPTED:
        submeter = db.get(Submeter, reading.submeter_id)
        if submeter is None:
            raise RuntimeError(f"Submeter not found for reading {reading.reading_id}")
        recalculate_bills_for_submeter(
            db,
            submeter,
            trigger_reading_id=reading.reading_id,
            actor_id=admin.user_id,
        )
    return reading, log
