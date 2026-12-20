from io import BytesIO

import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from PIL import Image, UnidentifiedImageError

from app.core.deps import get_verified_user
from app.schemas.ocr import OCRProcessResponse
from app.services.ocr.pipeline import OCRModelUnavailableError, process_ocr_image

from app.core.deps import DbSession, require_role
from app.models import Role, User
from typing import Annotated


router = APIRouter(
    prefix="/v1/ocr",
    tags=["ocr"],
    dependencies=[Depends(get_verified_user)],
)

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
SUPPORTED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}



@router.post("/process", response_model=OCRProcessResponse)
async def process_ocr(file: UploadFile = File(...)) -> OCRProcessResponse:
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "The image is too large. The limit is 5 MB",
        )
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The image is empty")

    try:
        with Image.open(BytesIO(data)) as uploaded:
            if uploaded.format not in SUPPORTED_IMAGE_FORMATS:
                raise HTTPException(
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    "Upload a JPG, PNG, or WebP image",
                )
            if uploaded.width * uploaded.height > MAX_IMAGE_PIXELS:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    "The image dimensions exceed the 20-megapixel limit",
                )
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
        return await run_in_threadpool(process_ocr_image, image)
    except OCRModelUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The OCR model weights are unavailable",
        ) from exc