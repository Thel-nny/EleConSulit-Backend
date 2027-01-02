from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import cv2
import math
import numpy as np

from app.core.config import settings

IMAGE_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
MAX_IMAGE_PIXELS = 20_000_000
KWH_SCALE = Decimal("0.001")
MAX_KWH = Decimal("999999999.999")


# Image Input Validation
def validate_image_format(image_format: str | None) -> str:
    normalized_format = image_format.upper() if image_format else None
    extension = IMAGE_EXTENSIONS.get(normalized_format)

    if extension is None:
        raise ValueError(f"Unsupported OCR image format: {image_format}")

    return extension


def validate_image_dimensions(
    width: int,
    height: int,
    max_pixels: int = MAX_IMAGE_PIXELS,
) -> None:
    if width <= 0 or height <= 0:
        raise ValueError("Image dimensions must be positive")
    if max_pixels <= 0:
        raise ValueError("The maximum image pixel count must be positive")
    if width * height > max_pixels:
        raise ValueError(f"The image dimensions exceed the {max_pixels}-pixel limit")


def validate_image_quality(
    image: np.ndarray,
    min_blur_score: float = 50.0,
) -> None:
    if image is None or image.size == 0:
        raise ValueError("Invalid or empty image")
    if not math.isfinite(min_blur_score) or min_blur_score < 0:
        raise ValueError("Minimum blur score must be a finite non-negative number")

    grayscale = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    blur_score = cv2.Laplacian(grayscale, cv2.CV_64F).var()

    if blur_score < min_blur_score:
        raise ValueError(f"Image is too blurry (score: {blur_score:.2f})")


# RF-DETR VALIDATION
def validate_detection_confidence(
    confidence: float,
    threshold: float = 0.5,
) -> bool:
    if not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ValueError("RF-DETR detection confidence must be between 0 and 1")
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("RF-DETR detection threshold must be between 0 and 1")

    return confidence >= threshold


# OCR Output Validation
def validate_display_digit_count(raw_text: str, expected_digits: int) -> None:
    integer_part = raw_text.strip().partition(".")[0]
    if not integer_part.isascii() or not integer_part.isdecimal():
        raise ValueError("OCR output is not a valid numeric meter reading")

    actual_digits = len(integer_part)
    if actual_digits != expected_digits:
        raise ValueError(
            f"OCR reading has {actual_digits} integer digits; "
            f"expected {expected_digits}"
        )


def validate_numeric_reading(reading_kwh: Decimal) -> Decimal:
    if not reading_kwh.is_finite() or reading_kwh < 0 or reading_kwh > MAX_KWH:
        raise ValueError("OCR output is outside the valid meter-reading range")

    try:
        normalized = reading_kwh.quantize(KWH_SCALE)
    except InvalidOperation:
        raise ValueError("OCR output has unsupported meter-reading precision") from None

    if normalized != reading_kwh:
        raise ValueError("OCR output has unsupported meter-reading precision")
    return normalized


def validate_ocr_confidence(confidence: Decimal | None) -> None:
    if confidence is None:
        return
    if not confidence.is_finite() or confidence < 0 or confidence > 100:
        raise ValueError("OCR confidence must be between 0 and 100")
    if confidence < Decimal(str(settings.ocr_confidence_threshold)):
        raise ValueError(
            f"OCR confidence {confidence}% is below the "
            f"{settings.ocr_confidence_threshold}% threshold"
        )


def validate_candidate_agreement(
    candidates: list[Decimal],
    minimum_agreement: float = 0.75,
) -> None:
    if not math.isfinite(minimum_agreement) or not 0 <= minimum_agreement <= 1:
        raise ValueError("Minimum candidate agreement must be between 0 and 1")
    if not candidates:
        raise ValueError("No OCR candidates available")

    counts = Counter(candidates)
    most_common_count = counts.most_common(1)[0][1]

    agreement = most_common_count / len(candidates)

    if agreement < minimum_agreement:
        raise ValueError(
            f"OCR candidates do not sufficiently agree "
            f"({agreement:.0%} agreement)"
        )


# Historical Reading Validation
def validate_reading_progression(
    previous_reading_kwh: Decimal | None,
    current_reading_kwh: Decimal,
) -> None:
    if not current_reading_kwh.is_finite():
        raise ValueError("Current reading must be a finite number")
    if previous_reading_kwh is not None and not previous_reading_kwh.is_finite():
        raise ValueError("Previous reading must be a finite number")
    if previous_reading_kwh is not None and current_reading_kwh < previous_reading_kwh:
        raise ValueError(
            f"Current reading {current_reading_kwh} kWh is less than "
            f"previous reading {previous_reading_kwh} kWh"
        )


def validate_timestamp(
    captured_at: datetime,
    previous_captured_at: datetime | None = None,
    now: datetime | None = None,
) -> None:
    if captured_at.tzinfo is None or captured_at.utcoffset() is None:
        raise ValueError("Capture timestamp must include timezone information")

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("Current timestamp must include timezone information")

    if captured_at.astimezone(timezone.utc) > current_time.astimezone(timezone.utc):
        raise ValueError("Capture timestamp cannot be in the future")

    if previous_captured_at is not None:
        if previous_captured_at.tzinfo is None or previous_captured_at.utcoffset() is None:
            raise ValueError("Previous timestamp must include timezone information")

        if captured_at.astimezone(timezone.utc) <= previous_captured_at.astimezone(timezone.utc):
            raise ValueError(
                "Capture timestamp must be later than the previous reading"
            )