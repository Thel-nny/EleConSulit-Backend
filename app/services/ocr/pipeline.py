from threading import Lock
from decimal import Decimal, InvalidOperation

import numpy as np

from app.schemas.ocr import (
    OCRBoundingBox,
    OCRDetection,
    OCRProcessResponse,
    OCRReading,
)
from app.services.ocr.preprocessing import preprocess_image
from app.services.ocr.recognition import recognize_text_paddle
from app.services.ocr.validation import (
    validate_candidate_agreement,
    validate_detection_confidence,
)
from app.services.ocr.detection import detect_and_crop

DETECTION_THRESHOLD = 0.5

_pipeline_lock = Lock()


class OCRModelUnavailableError(RuntimeError):
    """The trained meter-display detector weights are unavailable."""


def process_ocr_image(image: np.ndarray) -> OCRProcessResponse:
    """Detect meter displays and return the highest-confidence OCR result."""
    height, width = image.shape[:2]

    with _pipeline_lock:
        try:
            detected_displays = detect_and_crop(
                image,
                threshold=DETECTION_THRESHOLD,
            )
        except FileNotFoundError as exc:
            raise OCRModelUnavailableError("Detector weights are not installed") from exc

        detected_displays = [
            detection
            for detection in detected_displays
            if validate_detection_confidence(
                detection["confidence"],
                threshold=DETECTION_THRESHOLD,
            )
        ]

        detections = []
        for detection in detected_displays:
            x1, y1, x2, y2 = detection["bbox"]
            readings = {
                method: OCRReading(**recognize_text_paddle(processed))
                for method, processed in preprocess_image(detection["crop"]).items()
            }
            detections.append(
                OCRDetection(
                    index=detection["index"],
                    bbox=OCRBoundingBox(x1=x1, y1=y1, x2=x2, y2=y2),
                    detection_confidence=detection["confidence"],
                    readings=readings,
                )
            )

        candidates = [
            (detection, method, reading)
            for detection in detections
            for method, reading in detection.readings.items()
            if reading.raw_text
        ]
        if candidates:
            detection, method, reading = max(
                candidates,
                key=lambda candidate: (
                    candidate[2].confidence,
                    candidate[0].detection_confidence,
                ),
            )
            agreement_candidates = []
            for candidate in detection.readings.values():
                try:
                    value = Decimal(candidate.raw_text)
                except InvalidOperation:
                    continue
                if value.is_finite():
                    agreement_candidates.append(value)

            try:
                validate_candidate_agreement(agreement_candidates)
            except ValueError:
                detections = []
            else:
                detections = [
                    OCRDetection(
                        index=detection.index,
                        bbox=detection.bbox,
                        detection_confidence=detection.detection_confidence,
                        readings={method: reading},
                    )
                ]
        else:
            detections = []

    return OCRProcessResponse(
        image_width=width,
        image_height=height,
        detections=detections,
    )
