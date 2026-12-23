
from pathlib import Path
from functools import lru_cache
import cv2
import numpy as np

# Project directories
ROOT = Path(__file__).resolve().parents[1]

WEIGHTS = (
    ROOT
    / "trained-models"
    / "meter-displays"
    / "rf-detr-small"
    / "rf-detr-small.pth"
)

OUTPUT_DIR = ROOT / "runs" / "rfdetr" / "predictions"


@lru_cache(maxsize=1)
def _load_model():
    from rfdetr import RFDETRSmall

    if not WEIGHTS.is_file():
        raise FileNotFoundError(f"Model weights not found: {WEIGHTS}")
    return RFDETRSmall.from_checkpoint(str(WEIGHTS), device="cpu")


def _crop_detections(image, detections):
    """Extract display crops from RF-DETR detections."""

    height, width = image.shape[:2]
    results = []

    for index, (xyxy, confidence) in enumerate(
        zip(detections.xyxy, detections.confidence)
    ):
        x1, y1, x2, y2 = xyxy

        # Clamp bounding box coordinates
        x1 = max(0, min(int(np.floor(x1)), width))
        y1 = max(0, min(int(np.floor(y1)), height))
        x2 = max(0, min(int(np.ceil(x2)), width))
        y2 = max(0, min(int(np.ceil(y2)), height))

        if x2 <= x1 or y2 <= y1:
            continue

        crop = image[y1:y2, x1:x2].copy()

        results.append({
            "index": index,
            "crop": crop,
            "confidence": float(confidence),
            "bbox": (x1, y1, x2, y2)
        })

    return results


def detect_and_crop(image, threshold: float = 0.5):
    """
    Detect the meter display and return its crops.

    Args:
        image: Original OpenCV image.
        threshold: Detection confidence threshold.

    Returns:
        List of dictionaries containing crop, confidence,
        bounding box, and detection index.
    """

    detections = _load_model().predict(
        image,
        threshold=threshold
    )

    return _crop_detections(image, detections)
