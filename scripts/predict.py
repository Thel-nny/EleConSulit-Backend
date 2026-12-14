
from pathlib import Path
import cv2
import supervision as sv

from rfdetr import RFDETRSmall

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
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Load trained RF-DETR Small
print("Loading RF-DETR Small...")

model = RFDETRSmall.from_checkpoint(
    str(WEIGHTS),
    device="cpu"
)

print("Model loaded successfully!")


def predict(image_path: str):
    image_path = Path(image_path)

    if not image_path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")

    image = cv2.imread(str(image_path))

    if image is None:
        raise ValueError(f"Unable to read image: {image_path}")

    # Run object detection
    detections = model.predict(
        image,
        threshold=0.5
    )

    print("\nDetection results:")
    print("Number of detections:", len(detections))

    if len(detections) == 0:
        print("No display detected.")
        return

    # Draw bounding boxes
    annotated = sv.BoxAnnotator().annotate(
        scene=image.copy(),
        detections=detections
    )

    # Save annotated image
    annotated_path = OUTPUT_DIR / f"{image_path.stem}_detected.jpg"

    cv2.imwrite(str(annotated_path), annotated)

    print("Annotated image saved:", annotated_path)

    # Crop each detected display
    height, width = image.shape[:2]

    for index, (xyxy, confidence) in enumerate(
        zip(detections.xyxy, detections.confidence)
    ):
        x1, y1, x2, y2 = map(int, xyxy)

        # Clamp coordinates to image dimensions
        x1 = max(0, min(x1, width))
        x2 = max(0, min(x2, width))
        y1 = max(0, min(y1, height))
        y2 = max(0, min(y2, height))

        if x2 <= x1 or y2 <= y1:
            continue

        crop = image[y1:y2, x1:x2]

        crop_path = OUTPUT_DIR / f"{image_path.stem}_crop_{index}.jpg"

        cv2.imwrite(str(crop_path), crop)

        print(f"\nDetection {index + 1}")
        print(f"Confidence: {confidence:.4f}")
        print(f"Bounding box: {x1}, {y1}, {x2}, {y2}")
        print("Crop saved:", crop_path)


if __name__ == "__main__":
    predict(ROOT / "ocr-dataset" / "digital-static" / "Mtr12_jpg.jpg")
    predict(ROOT / "ocr-dataset" / "digital-wheel" / "img12_jpeg.jpg")
