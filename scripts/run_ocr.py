from pathlib import Path
import cv2

from app.services.ocr.detection import detect_and_crop
from app.services.ocr.preprocessing import (
    load_image,
    preprocess_image
)
from app.services.ocr.recognition import (
    recognize_text_paddle
)


ROOT = Path(__file__).resolve().parents[1]

# Test the first five dataset images in filename order
DIGITAL_IMAGES_DIR = (
    ROOT
    / "ocr-dataset"
    / "EleConSulit Meter Display Detect.v1i.yolov8"
    / "images"
    / "digital"
)
TEST_IMAGES = sorted(
    path
    for path in DIGITAL_IMAGES_DIR.iterdir()
    if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png"}
)[:5]

if not TEST_IMAGES:
    raise FileNotFoundError(f"No images found in: {DIGITAL_IMAGES_DIR}")

# Output directory
OUTPUT_DIR = ROOT / "runs" / "ocr"


def main():
    for image_path in TEST_IMAGES:
        image = load_image(str(image_path))

        detections = detect_and_crop(
            image,
            threshold=0.5
        )

        if not detections:
            print(f"No meter display detected in {image_path.name}.")
            continue

        # Create output directory for this image
        image_output = OUTPUT_DIR / image_path.stem
        image_output.mkdir(parents=True, exist_ok=True)

        for detection in detections:
            index = detection["index"]
            crop = detection["crop"]

            detection_output = (
                image_output / f"detection_{index}"
            )
            detection_output.mkdir(
                parents=True,
                exist_ok=True
            )

            # Save original crop
            crop_path = detection_output / "cropped.jpg"
            cv2.imwrite(str(crop_path), crop)

            processed_images = preprocess_image(crop)

            print(f"\n========== PADDLE OCR: {image_path.name} ==========")
            print("Detection confidence:", detection["confidence"])

            for method, processed in processed_images.items():
                paddle_result = recognize_text_paddle(processed)

                print(f"\nPreprocessing: {method}")

                print("PaddleOCR:")
                print("  Reading:", paddle_result["raw_text"])
                print("  Confidence:", paddle_result["confidence"])

                # Save processed image
                output_path = (
                    detection_output / f"{method}.jpg"
                )

                cv2.imwrite(
                    str(output_path),
                    processed
                )

        print(f"\nResults saved to: {image_output}")


if __name__ == "__main__":
    main()
