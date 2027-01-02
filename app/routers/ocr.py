from datetime import datetime
from io import BytesIO
import uuid

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from PIL import Image, UnidentifiedImageError
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.core.clock import Now, as_utc, manila_today
from app.core.deps import DbSession, VerifiedUser
from app.models import Device, Room, Submeter, TenantAssignment
from app.schemas.ocr import OCRProcessSavedResponse
from app.services.access import get_room_for_user
from app.services.ocr.pipeline import OCRModelUnavailableError, process_ocr_image
from app.services.ocr.readings import save_ocr_reading
from app.services.ocr.validation import (
    validate_image_dimensions,
    validate_image_format,
    validate_image_quality,
    validate_timestamp,
)
from app.services.summary import manila_day_start_of


router = APIRouter(
    prefix="/v1/ocr",
    tags=["ocr"],
)

MAX_IMAGE_BYTES = 5 * 1024 * 1024


@router.post("/process", response_model=OCRProcessSavedResponse)
async def process_ocr(
    user: VerifiedUser,
    db: DbSession,
    now: Now,
    device_id: uuid.UUID = Form(...),
    captured_at: datetime | None = Form(default=None),
    file: UploadFile = File(...),
) -> OCRProcessSavedResponse:
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "The image is too large. The limit is 5 MB",
        )
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The image is empty")

    image_format = None
    try:
        with Image.open(BytesIO(data)) as uploaded:
            try:
                validate_image_format(uploaded.format)
            except ValueError:
                raise HTTPException(
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    "Upload a JPG, PNG, or WebP image",
                ) from None
            image_format = uploaded.format
            try:
                validate_image_dimensions(uploaded.width, uploaded.height)
            except ValueError:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    "The image dimensions exceed the 20-megapixel limit",
                ) from None
    except Image.DecompressionBombError:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "The image dimensions exceed the 20-megapixel limit",
        ) from None
    except (UnidentifiedImageError, OSError):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "The uploaded file is not a valid image",
        ) from None

    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "The uploaded file is not a valid image",
        )
    try:
        validate_image_quality(image)
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            str(exc),
        ) from exc

    device = db.get(Device, device_id)
    if device is None or device.submeter_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    submeter = db.get(Submeter, device.submeter_id)
    if submeter is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    get_room_for_user(db, user, submeter.room_id, manila_today(now))

    capture_timestamp = captured_at if captured_at is not None else as_utc(now)
    try:
        validate_timestamp(capture_timestamp, now=as_utc(now))
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            str(exc),
        ) from exc
    reading_time = as_utc(capture_timestamp)
    if reading_time < manila_day_start_of(submeter.initial_reading_date):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "The capture time cannot be before the submeter's initial reading date",
        )

    try:
        result = await run_in_threadpool(process_ocr_image, image)
    except OCRModelUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The OCR model weights are unavailable",
        ) from exc

    assert image_format is not None
    try:
        reading = save_ocr_reading(
            db,
            submeter.submeter_id,
            device.device_id,
            data,
            image_format,
            reading_time,
            result,
        )
    except IntegrityError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A reading already exists for this unit at that capture time",
        ) from exc

    return OCRProcessSavedResponse(
        reading_id=reading.reading_id,
        reading_status=reading.status.value,
        flag_reason=reading.flag_reason,
        **result.model_dump(),
    )