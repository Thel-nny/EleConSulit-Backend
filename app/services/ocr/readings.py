import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import cv2
import numpy as np
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import MeterReading, ReadingSource, ReadingStatus, Submeter
from app.schemas.ocr import OCRProcessResponse
from app.services.ocr.validation import (
    validate_display_digit_count,
    validate_image_format,
    validate_numeric_reading,
    validate_ocr_confidence,
    validate_reading_progression,
)
from app.services.usage_recalculation import recalculate_bills_for_submeter


def save_ocr_reading(
    db: Session,
    submeter_id: uuid.UUID,
    device_id: uuid.UUID,
    image_data: bytes,
    image_format: str,
    captured_at: datetime,
    result: OCRProcessResponse,
) -> MeterReading:
    """Persist the OCR value and store its detected display crop locally."""
    extension = validate_image_format(image_format)

    raw_text, reading_kwh, confidence, flag_reason = _extract_reading(result)
    submeter = None
    if reading_kwh is not None:
        submeter = db.get(Submeter, submeter_id)
        if submeter is None:
            raise ValueError(f"Submeter not found: {submeter_id}")
        try:
            validate_display_digit_count(raw_text, submeter.num_digits)
        except ValueError as exc:
            flag_reason = str(exc)

    if flag_reason is not None:
        reading_status = ReadingStatus.FLAGGED
    else:
        try:
            validate_ocr_confidence(confidence)
        except ValueError as exc:
            reading_status = ReadingStatus.FLAGGED
            flag_reason = str(exc)
        else:
            reading_status = ReadingStatus.ACCEPTED

    if reading_kwh is not None and submeter is not None:
        previous = db.scalar(
            select(MeterReading)
            .where(
                MeterReading.submeter_id == submeter_id,
                MeterReading.status == ReadingStatus.ACCEPTED,
                MeterReading.reading_kwh.is_not(None),
                MeterReading.captured_at < captured_at,
            )
            .order_by(MeterReading.captured_at.desc())
            .limit(1)
        )
        previous_reading_kwh = (
            previous.reading_kwh if previous is not None else submeter.initial_reading_kwh
        )
        try:
            validate_reading_progression(previous_reading_kwh, reading_kwh)
        except ValueError as exc:
            reading_status = ReadingStatus.FLAGGED
            if flag_reason is None:
                flag_reason = str(exc)

    reading_id = uuid.uuid4()
    image_key = f"readings/{reading_id.hex}{extension}"
    image_path = Path(settings.upload_dir).resolve() / image_key
    stored_image_data = _cropped_image_data(image_data, extension, result)
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(stored_image_data)

    reading = MeterReading(
        reading_id=reading_id,
        submeter_id=submeter_id,
        device_id=device_id,
        source=ReadingSource.DEVICE,
        reading_kwh=reading_kwh,
        ocr_confidence=confidence,
        status=reading_status,
        flag_reason=flag_reason,
        image_path=image_key,
        captured_at=captured_at,
    )
    db.add(reading)
    try:
        db.flush()
        if reading.status == ReadingStatus.ACCEPTED:
            if submeter is None:
                raise RuntimeError(f"Submeter not found for reading {reading.reading_id}")
            recalculate_bills_for_submeter(
                db,
                submeter,
                trigger_reading_id=reading.reading_id,
            )
        db.commit()
        db.refresh(reading)
    except SQLAlchemyError:
        db.rollback()
        image_path.unlink(missing_ok=True)
        raise

    return reading


def _extract_reading(
    result: OCRProcessResponse,
) -> tuple[str, Decimal | None, Decimal | None, str | None]:
    candidates = [
        (reading, detection.detection_confidence)
        for detection in result.detections
        for reading in detection.readings.values()
        if reading.raw_text
    ]
    if not candidates:
        return "", None, None, "OCR could not read a meter value"

    recognized, _ = max(
        candidates,
        key=lambda item: (item[0].confidence, item[1]),
    )
    confidence = Decimal(str(recognized.confidence)).quantize(Decimal("0.01"))
    try:
        value = Decimal(recognized.raw_text)
    except InvalidOperation:
        return (
            recognized.raw_text,
            None,
            confidence,
            "OCR output is not a valid numeric meter reading",
        )

    try:
        value = validate_numeric_reading(value)
    except ValueError as exc:
        return recognized.raw_text, None, confidence, str(exc)
    return recognized.raw_text, value, confidence, None


def _cropped_image_data(
    image_data: bytes,
    extension: str,
    result: OCRProcessResponse,
) -> bytes:
    if not result.detections:
        return image_data

    image = cv2.imdecode(np.frombuffer(image_data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Unable to decode the uploaded image for OCR cropping")

    height, width = image.shape[:2]
    bbox = result.detections[0].bbox
    x1 = max(0, min(bbox.x1, width))
    y1 = max(0, min(bbox.y1, height))
    x2 = max(0, min(bbox.x2, width))
    y2 = max(0, min(bbox.y2, height))
    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        raise ValueError("OCR produced an empty meter-display crop")

    encoded_successfully, encoded = cv2.imencode(extension, crop)
    if not encoded_successfully:
        raise ValueError("Unable to encode the cropped OCR image")
    return encoded.tobytes()
