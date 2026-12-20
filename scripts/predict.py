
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


# def predict(image_path: str, threshold: float = 0.5):
#     """Detect displays, save annotations and crops."""

#     image_path = Path(image_path)

#     if not image_path.exists():
#         raise FileNotFoundError(f"Image not found: {image_path}")

#     image = cv2.imread(str(image_path))

#     if image is None:
#         raise ValueError(f"Unable to read image: {image_path}")

#     # Run detection once
#     detections = _load_model().predict(
#         image,
#         threshold=threshold
#     )

#     results = _crop_detections(image, detections)

#     print("\nDetection results:")
#     print("Number of detections:", len(results))

#     if not results:
#         print("No display detected.")
#         return []

#     import supervision as sv

#     OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

#     # Annotate using the same detection result
#     annotated = sv.BoxAnnotator().annotate(
#         scene=image.copy(),
#         detections=detections
#     )

#     annotated_path = (
#         OUTPUT_DIR / f"{image_path.stem}_detected.jpg"
#     )

#     cv2.imwrite(str(annotated_path), annotated)

#     print("Annotated image saved:", annotated_path)

#     # Save individual crops
#     for result in results:
#         index = result["index"]

#         crop_path = (
#             OUTPUT_DIR
#             / f"{image_path.stem}_crop_{index}.jpg"
#         )

#         cv2.imwrite(str(crop_path), result["crop"])

#         print(f"\nDetection {index + 1}")
#         print(f"Confidence: {result['confidence']:.4f}")
#         print(f"Bounding box: {result['bbox']}")
#         print("Crop saved:", crop_path)

#     return results


# if __name__ == "__main__":

#     predict(
#         ROOT / "ocr-dataset" / "digital-static" / "Mtr12_jpg.jpg"
#     )

#     predict(
#         ROOT / "ocr-dataset" / "digital-wheel" / "img12_jpeg.jpg"
#     )
