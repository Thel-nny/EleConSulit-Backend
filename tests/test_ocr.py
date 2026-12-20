import io

import numpy as np
from PIL import Image

from app.models import Role
from app.schemas.ocr import OCRProcessResponse
from app.services.ocr import pipeline
from app.services.ocr.pipeline import OCRModelUnavailableError
from tests.conftest import auth_header, make_user


def _image_bytes() -> bytes:
    image = Image.new("RGB", (4, 3), color="white")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_ocr_process_requires_verified_login(client, db, monkeypatch):
    response = client.post(
        "/api/v1/ocr/process",
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 401

    make_user(db, "ocr-unverified@test.local", Role.TENANT, verified=False)
    response = client.post(
        "/api/v1/ocr/process",
        headers=auth_header(client, "ocr-unverified@test.local"),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 403

    make_user(db, "ocr@test.local", Role.TENANT)
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda image: OCRProcessResponse(
            image_width=image.shape[1], image_height=image.shape[0], detections=[]
        ),
    )
    response = client.post(
        "/api/v1/ocr/process",
        headers=auth_header(client, "ocr@test.local"),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 200


def test_ocr_process_returns_detection_and_preprocessing_results(client, db, monkeypatch):
    make_user(db, "ocr-result@test.local", Role.TENANT)

    def detect(image, threshold):
        assert threshold == pipeline.DETECTION_THRESHOLD
        return [
            {
                "index": 0,
                "bbox": (0, 0, image.shape[1], image.shape[0]),
                "confidence": 0.9,
                "crop": image,
            }
        ]

    def recognize(image):
        assert image.shape == (3, 4, 3)
        return {
            "raw_text": "123.4",
            "confidence": 95.0,
            "recognized_parts": ["123.4"],
        }

    monkeypatch.setattr(pipeline, "detect_and_crop", detect)
    monkeypatch.setattr(pipeline, "preprocess_image", lambda crop: {"enhanced": crop})
    monkeypatch.setattr(pipeline, "recognize_text_paddle", recognize)

    response = client.post(
        "/api/v1/ocr/process",
        headers=auth_header(client, "ocr-result@test.local"),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 200
    assert response.json() == {
        "image_width": 4,
        "image_height": 3,
        "detections": [
            {
                "index": 0,
                "bbox": {"x1": 0, "y1": 0, "x2": 4, "y2": 3},
                "detection_confidence": 0.9,
                "readings": {
                    "enhanced": {
                        "raw_text": "123.4",
                        "confidence": 95.0,
                        "recognized_parts": ["123.4"],
                    }
                },
            }
        ],
    }


def test_ocr_process_returns_only_highest_confidence_reading(monkeypatch):
    image = np.zeros((3, 4, 3), dtype=np.uint8)

    monkeypatch.setattr(
        pipeline,
        "detect_and_crop",
        lambda image, threshold: [
            {
                "index": 0,
                "bbox": (0, 0, 4, 3),
                "confidence": 0.8,
                "crop": image,
            },
            {
                "index": 1,
                "bbox": (0, 0, 4, 3),
                "confidence": 0.95,
                "crop": image,
            },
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
            {"raw_text": "123.4", "confidence": 97.0, "recognized_parts": ["123.4"]},
            {"raw_text": "12", "confidence": 88.0, "recognized_parts": ["12"]},
            {"raw_text": "123.45", "confidence": 98.0, "recognized_parts": ["123.45"]},
        ]
    )
    monkeypatch.setattr(
        pipeline,
        "recognize_text_paddle",
        lambda crop: next(recognized),
    )

    response = pipeline.process_ocr_image(image)

    assert len(response.detections) == 1
    assert response.detections[0].index == 1
    assert set(response.detections[0].readings) == {"second"}
    assert response.detections[0].readings["second"].raw_text == "123.45"
    assert response.detections[0].readings["second"].confidence == 98.0


def test_ocr_process_reports_missing_model(client, db, monkeypatch):
    make_user(db, "ocr-unavailable@test.local", Role.TENANT)

    def unavailable(image):
        assert image.shape == (3, 4, 3)
        raise OCRModelUnavailableError

    monkeypatch.setattr("app.routers.ocr.process_ocr_image", unavailable)
    response = client.post(
        "/api/v1/ocr/process",
        headers=auth_header(client, "ocr-unavailable@test.local"),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "The OCR model weights are unavailable"


def test_ocr_process_rejects_invalid_and_oversized_images(client, db):
    make_user(db, "ocr-invalid@test.local", Role.TENANT)
    headers = auth_header(client, "ocr-invalid@test.local")

    invalid = client.post(
        "/api/v1/ocr/process",
        headers=headers,
        files={"file": ("meter.png", b"not an image", "image/png")},
    )
    assert invalid.status_code == 422

    oversized = client.post(
        "/api/v1/ocr/process",
        headers=headers,
        files={"file": ("meter.png", b"x" * (5 * 1024 * 1024 + 1), "image/png")},
    )
    assert oversized.status_code == 413
