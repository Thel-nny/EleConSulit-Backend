
from pathlib import Path
import cv2

from app.services.ocr.preprocessing import (
    load_image,
    preprocess_image
)

from app.services.ocr.recognition import (
    configure_tesseract,
    recognize_text
)

from scripts.predict import detect_and_crop


# Project root
ROOT = Path(__file__).resolve().parents[1]

# Test images
TEST_IMAGES = [
    ROOT / "ocr-dataset" / "digital-static" / "Mtr12_jpg.jpg",
    ROOT / "ocr-dataset" / "digital-wheel" / "img12_jpeg.jpg"
]

# Output directory
OUTPUT_DIR = ROOT / "runs" / "ocr"


def main():

    # Configure Tesseract
    configure_tesseract()

    for image_path in TEST_IMAGES:

        print("\n" + "=" * 50)
        print(f"IMAGE: {image_path.name}")
        print("=" * 50)

        # 1. Load original image
        image = load_image(str(image_path))

        # 2. Detect and crop display using RF-DETR
        detections = detect_and_crop(
            image,
            threshold=0.5
        )

        if not detections:
            print("No display detected. Skipping image.")
            continue

        # Create output directory for this image
        image_output = OUTPUT_DIR / image_path.stem
        image_output.mkdir(parents=True, exist_ok=True)

        # 3. Process each detected display
        for detection in detections:

            index = detection["index"]
            crop = detection["crop"]
            confidence = detection["confidence"]

            print(f"\nDetection: {index + 1}")
            print(f"Detection confidence: {confidence:.2f}")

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

            # 4. Generate preprocessing variants
            processed_images = preprocess_image(crop)

            print("\nOCR RESULTS")
            print("-" * 50)

            # 5. Run Tesseract on each variant
            for method, processed in processed_images.items():

                result = recognize_text(processed)

                print(f"Method: {method}")
                print(f"Reading: {result['raw_text']}")
                print(f"OCR confidence: {result['confidence']}")
                print(
                    f"Recognized parts: "
                    f"{result['recognized_parts']}"
                )
                print("-" * 30)

                # 6. Save processed image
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
