from datetime import datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pytest

from app.services.ocr import detection, pipeline
from app.services.ocr.validation import (
    validate_candidate_agreement,
    validate_image_dimensions,
    validate_image_format,
    validate_image_quality,
    validate_detection_confidence,
    validate_display_digit_count,
    validate_numeric_reading,
    validate_ocr_confidence,
    validate_reading_progression,
    validate_timestamp,
)
from scripts import download_model


def test_detector_uses_the_model_download_path():
    assert detection.WEIGHTS == download_model.MODEL_PATH


def test_validate_image_format_returns_extension_and_rejects_unsupported_format():
    assert validate_image_format("JPEG") == ".jpg"
    with pytest.raises(ValueError, match="Unsupported OCR image format"):
        validate_image_format("GIF")
    with pytest.raises(ValueError, match="Unsupported OCR image format"):
        validate_image_format(None)


def test_validate_image_dimensions_enforces_positive_size_and_pixel_limit():
    validate_image_dimensions(100, 100, max_pixels=10_000)
    with pytest.raises(ValueError, match="must be positive"):
        validate_image_dimensions(0, 100)
    with pytest.raises(ValueError, match="pixel limit"):
        validate_image_dimensions(101, 100, max_pixels=10_000)


def test_validate_image_quality_rejects_blurry_images():
    sharp_image = np.tile(
        np.array([[0, 255], [255, 0]], dtype=np.uint8),
        (20, 20),
    )
    sharp_image = np.repeat(sharp_image[:, :, np.newaxis], 3, axis=2)
    validate_image_quality(sharp_image)

    with pytest.raises(ValueError, match="too blurry"):
        validate_image_quality(np.zeros((40, 40, 3), dtype=np.uint8))


def test_validate_detection_confidence_applies_threshold_and_rejects_invalid_scores():
    assert validate_detection_confidence(0.5, threshold=0.5)
    assert not validate_detection_confidence(0.49, threshold=0.5)
    with pytest.raises(ValueError, match="between 0 and 1"):
        validate_detection_confidence(float("nan"))
    with pytest.raises(ValueError, match="between 0 and 1"):
        validate_detection_confidence(1.01)


def test_pipeline_does_not_run_ocr_on_low_confidence_detections(monkeypatch):
    image = np.zeros((3, 4, 3), dtype=np.uint8)
    monkeypatch.setattr(
        pipeline,
        "detect_and_crop",
        lambda _image, threshold: [
            {"index": 0, "bbox": (0, 0, 4, 3), "confidence": 0.49, "crop": image},
            {"index": 1, "bbox": (0, 0, 4, 3), "confidence": 0.9, "crop": image},
        ],
    )
    monkeypatch.setattr(
        pipeline,
        "preprocess_image",
        lambda crop: {"enhanced": crop},
    )
    monkeypatch.setattr(
        pipeline,
        "recognize_text_paddle",
        lambda _crop: {
            "raw_text": "123",
            "confidence": 90.0,
            "recognized_parts": ["123"],
        },
    )

    response = pipeline.process_ocr_image(image)

    assert [detection.index for detection in response.detections] == [1]


def test_pipeline_rejects_disagreeing_ocr_candidates(monkeypatch):
    image = np.zeros((3, 4, 3), dtype=np.uint8)
    monkeypatch.setattr(
        pipeline,
        "detect_and_crop",
        lambda _image, threshold: [
            {"index": 0, "bbox": (0, 0, 4, 3), "confidence": 0.9, "crop": image},
        ],
    )
    monkeypatch.setattr(
        pipeline,
        "preprocess_image",
        lambda crop: {"first": crop, "second": crop},
    )
    recognized = iter(
        [
            {"raw_text": "123", "confidence": 90.0, "recognized_parts": ["123"]},
            {"raw_text": "124", "confidence": 95.0, "recognized_parts": ["124"]},
        ]
    )
    monkeypatch.setattr(
        pipeline,
        "recognize_text_paddle",
        lambda _crop: next(recognized),
    )

    response = pipeline.process_ocr_image(image)

    assert response.detections == []


def test_validate_candidate_agreement_enforces_minimum_ratio():
    validate_candidate_agreement(
        [Decimal("123.4"), Decimal("123.4"), Decimal("123.4"), Decimal("123.5")]
    )
    with pytest.raises(ValueError, match="do not sufficiently agree"):
        validate_candidate_agreement([Decimal("123.4"), Decimal("123.5")])


def test_display_digit_count_preserves_leading_zeroes_and_checks_integer_part():
    validate_display_digit_count("00123.4", expected_digits=5)

    with pytest.raises(ValueError, match="3 integer digits; expected 5"):
        validate_display_digit_count("123.4", expected_digits=5)


@pytest.mark.parametrize(
    "value",
    [Decimal("-0.001"), Decimal("NaN"), Decimal("1000000000"), Decimal("1.0001")],
)
def test_validate_numeric_reading_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        validate_numeric_reading(value)


def test_validate_numeric_reading_normalizes_supported_precision():
    assert validate_numeric_reading(Decimal("123.400")) == Decimal("123.400")


def test_validate_ocr_confidence_flags_low_scores_and_rejects_invalid_scores():
    validate_ocr_confidence(None)
    validate_ocr_confidence(Decimal("60"))
    with pytest.raises(ValueError, match="below"):
        validate_ocr_confidence(Decimal("59.99"))
    with pytest.raises(ValueError, match="between 0 and 100"):
        validate_ocr_confidence(Decimal("100.01"))


def test_validate_reading_progression_rejects_decreases():
    validate_reading_progression(Decimal("100"), Decimal("100"))
    with pytest.raises(ValueError, match="less than"):
        validate_reading_progression(Decimal("100"), Decimal("99.999"))


def test_validate_timestamp_rejects_naive_and_future_values():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    validate_timestamp(now, now=now)
    with pytest.raises(ValueError, match="timezone"):
        validate_timestamp(datetime(2026, 1, 1), now=now)
    with pytest.raises(ValueError, match="future"):
        validate_timestamp(now + timedelta(seconds=1), now=now)
