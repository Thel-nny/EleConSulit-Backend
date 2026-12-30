import io
import uuid
from pathlib import Path
from datetime import date
from decimal import Decimal

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from app.core.config import settings
from app.models import (
    Device,
    MeterReading,
    MeterType,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
)
from app.schemas.ocr import OCRProcessResponse
from app.services.ocr import pipeline
from app.services.ocr.pipeline import OCRModelUnavailableError
from tests.conftest import auth_header, make_user


@pytest.fixture(autouse=True)
def _use_temporary_ocr_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


def _image_bytes() -> bytes:
    pixels = np.array(
        [
            [0, 255, 0, 255],
            [255, 0, 255, 0],
            [0, 255, 0, 255],
        ],
        dtype=np.uint8,
    )
    image = Image.fromarray(pixels).convert("RGB")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _image_pixels(image_data: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(image_data)) as image:
        return np.asarray(image.convert("RGB"))


def _make_unit(db, landlord_id):
    property = Property(
        landlord_id=landlord_id,
        name="OCR Test Property",
        address="Iloilo City",
    )
    room = Room(property=property, name="OCR Test Unit")
    submeter = Submeter(
        room=room,
        meter_type=MeterType.DIGITAL_WHEEL,
        num_digits=5,
        decimal_places=1,
        max_load_kw=Decimal("3.00"),
        initial_reading_kwh=Decimal("100.000"),
        initial_reading_date=date(2026, 1, 1),
    )
    db.add_all([property, room, submeter])
    db.flush()
    device = Device(
        submeter_id=submeter.submeter_id,
        serial_number=f"ESP-{uuid.uuid4()}",
        device_key_hash=uuid.uuid4().hex * 2,
    )
    db.add(device)
    db.commit()
    return room, device


def _upload_fields(device):
    return {
        "device_id": str(device.device_id),
        "captured_at": "2026-01-02T00:00:00Z",
    }


def test_ocr_process_requires_verified_login(client, db, monkeypatch):
    response = client.post(
        "/v1/ocr/process",
        data={"device_id": str(uuid.uuid4())},
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 401

    make_user(db, "ocr-unverified@test.local", Role.TENANT, verified=False)
    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-unverified@test.local"),
        data={"device_id": str(uuid.uuid4())},
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 403

    user = make_user(db, "ocr@test.local", Role.LANDLORD)
    room, device = _make_unit(db, user.user_id)
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda image: OCRProcessResponse(
            image_width=image.shape[1], image_height=image.shape[0], detections=[]
        ),
    )
    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 200
    assert response.json()["reading_status"] == "FLAGGED"


def test_ocr_process_returns_detection_and_preprocessing_results(client, db, monkeypatch):
    user = make_user(db, "ocr-result@test.local", Role.LANDLORD)
    room, device = _make_unit(db, user.user_id)
    image_data = _image_bytes()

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
            "raw_text": "00123.4",
            "confidence": 95.0,
            "recognized_parts": ["00123.4"],
        }

    monkeypatch.setattr(pipeline, "detect_and_crop", detect)
    monkeypatch.setattr(pipeline, "preprocess_image", lambda crop: {"enhanced": crop})
    monkeypatch.setattr(pipeline, "recognize_text_paddle", recognize)

    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-result@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", image_data, "image/png")},
    )

    assert response.status_code == 200
    body = response.json()
    reading_id = uuid.UUID(body.pop("reading_id"))
    assert body.pop("reading_status") == "ACCEPTED"
    assert body.pop("flag_reason") is None
    assert body == {
        "image_width": 4,
        "image_height": 3,
        "detections": [
            {
                "index": 0,
                "bbox": {"x1": 0, "y1": 0, "x2": 4, "y2": 3},
                "detection_confidence": 0.9,
                "readings": {
                    "enhanced": {
                        "raw_text": "00123.4",
                        "confidence": 95.0,
                        "recognized_parts": ["00123.4"],
                    }
                },
            }
        ],
    }
    reading = db.scalar(select(MeterReading).where(MeterReading.reading_id == reading_id))
    assert reading is not None
    assert reading.submeter_id == room.submeter.submeter_id
    assert reading.reading_kwh == Decimal("123.400")
    assert reading.ocr_confidence == Decimal("95.00")
    assert reading.status == ReadingStatus.ACCEPTED
    assert reading.device_id == device.device_id
    assert reading.source == ReadingSource.DEVICE
    assert reading.captured_at.isoformat().startswith("2026-01-02T00:00:00")
    saved_image = (Path(settings.upload_dir) / reading.image_path).read_bytes()
    assert np.array_equal(_image_pixels(saved_image), _image_pixels(image_data))


def test_ocr_process_flags_reading_with_wrong_meter_digit_count(client, db, monkeypatch):
    user = make_user(db, "ocr-wrong-digits@test.local", Role.LANDLORD)
    room, device = _make_unit(db, user.user_id)
    image_data = _image_bytes()
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda image: OCRProcessResponse(
            image_width=image.shape[1],
            image_height=image.shape[0],
            detections=[
                {
                    "index": 0,
                    "bbox": {"x1": 1, "y1": 0, "x2": 3, "y2": 3},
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
        ),
    )

    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-wrong-digits@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", image_data, "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["reading_status"] == "FLAGGED"
    assert response.json()["flag_reason"] == (
        "OCR reading has 3 integer digits; expected 5"
    )
    reading = db.scalar(
        select(MeterReading).where(
            MeterReading.submeter_id == room.submeter.submeter_id
        )
    )
    assert reading is not None
    assert reading.reading_kwh == Decimal("123.400")
    assert reading.status == ReadingStatus.FLAGGED
    saved_image = (Path(settings.upload_dir) / reading.image_path).read_bytes()
    assert np.array_equal(
        _image_pixels(saved_image),
        _image_pixels(image_data)[:, 1:3],
    )


def test_ocr_process_flags_low_confidence_value(client, db, monkeypatch):
    user = make_user(db, "ocr-low-confidence@test.local", Role.LANDLORD)
    room, device = _make_unit(db, user.user_id)
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda image: OCRProcessResponse(
            image_width=image.shape[1],
            image_height=image.shape[0],
            detections=[
                {
                    "index": 0,
                    "bbox": {"x1": 0, "y1": 0, "x2": 4, "y2": 3},
                    "detection_confidence": 0.9,
                    "readings": {
                        "enhanced": {
                            "raw_text": "00123.4",
                            "confidence": 40.0,
                            "recognized_parts": ["00123.4"],
                        }
                    },
                }
            ],
        ),
    )

    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-low-confidence@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["reading_status"] == "FLAGGED"
    assert "below" in response.json()["flag_reason"]
    reading = db.scalar(select(MeterReading).where(MeterReading.submeter_id == room.submeter.submeter_id))
    assert reading is not None
    assert reading.reading_kwh == Decimal("123.400")
    assert reading.status == ReadingStatus.FLAGGED


def test_ocr_process_flags_a_reading_below_the_initial_value(client, db, monkeypatch):
    user = make_user(db, "ocr-decreasing@test.local", Role.LANDLORD)
    room, device = _make_unit(db, user.user_id)
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda image: OCRProcessResponse(
            image_width=image.shape[1],
            image_height=image.shape[0],
            detections=[
                {
                    "index": 0,
                    "bbox": {"x1": 0, "y1": 0, "x2": 4, "y2": 3},
                    "detection_confidence": 0.9,
                    "readings": {
                        "enhanced": {
                            "raw_text": "00099.9",
                            "confidence": 95.0,
                            "recognized_parts": ["00099.9"],
                        }
                    },
                }
            ],
        ),
    )

    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-decreasing@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["reading_status"] == "FLAGGED"
    assert "less than previous reading" in response.json()["flag_reason"]


def test_ocr_process_cannot_write_to_another_landlords_unit(client, db, monkeypatch):
    make_user(db, "ocr-owner@test.local", Role.LANDLORD)
    other = make_user(db, "ocr-other@test.local", Role.LANDLORD)
    room, device = _make_unit(db, other.user_id)
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda _image: pytest.fail("OCR should not run for an inaccessible unit"),
    )

    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-owner@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 404
    assert db.scalar(select(MeterReading)) is None


def test_ocr_process_rejects_an_unpaired_device(client, db, monkeypatch):
    user = make_user(db, "ocr-unpaired@test.local", Role.LANDLORD)
    _, device = _make_unit(db, user.user_id)
    device.submeter_id = None
    db.commit()
    monkeypatch.setattr(
        "app.routers.ocr.process_ocr_image",
        lambda _image: pytest.fail("OCR should not run for an unpaired device"),
    )

    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-unpaired@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 404
    assert db.scalar(select(MeterReading)) is None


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
            {"raw_text": "123.45", "confidence": 90.0, "recognized_parts": ["123.45"]},
            {"raw_text": "123.45", "confidence": 97.0, "recognized_parts": ["123.45"]},
            {"raw_text": "123.45", "confidence": 88.0, "recognized_parts": ["123.45"]},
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
    user = make_user(db, "ocr-unavailable@test.local", Role.LANDLORD)
    room, device = _make_unit(db, user.user_id)

    def unavailable(image):
        assert image.shape == (3, 4, 3)
        raise OCRModelUnavailableError

    monkeypatch.setattr("app.routers.ocr.process_ocr_image", unavailable)
    response = client.post(
        "/v1/ocr/process",
        headers=auth_header(client, "ocr-unavailable@test.local"),
        data=_upload_fields(device),
        files={"file": ("meter.png", _image_bytes(), "image/png")},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "The OCR model weights are unavailable"


def test_ocr_process_rejects_invalid_and_oversized_images(client, db):
    make_user(db, "ocr-invalid@test.local", Role.TENANT)
    headers = auth_header(client, "ocr-invalid@test.local")

    invalid = client.post(
        "/v1/ocr/process",
        headers=headers,
        data={"device_id": str(uuid.uuid4())},
        files={"file": ("meter.png", b"not an image", "image/png")},
    )
    assert invalid.status_code == 422

    oversized = client.post(
        "/v1/ocr/process",
        headers=headers,
        data={"device_id": str(uuid.uuid4())},
        files={"file": ("meter.png", b"x" * (5 * 1024 * 1024 + 1), "image/png")},
    )
    assert oversized.status_code == 413
