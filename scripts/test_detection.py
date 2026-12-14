
import cv2

from app.services.ocr.detection import (
    detect_display_candidates,
    crop_display,
)


IMAGE_PATH = "ocr-dataset/digital-wheel/KakaoTalk_20230213_214802917_06_jpg.jpg"
# IMAGE_PATH = "ocr-dataset/digital-static/img19_jpeg.jpg"


# Change this depending on the image.
METER_TYPE = "digital_wheel"  # or "digital_wheel"


def main():
    image = cv2.imread(IMAGE_PATH)

    if image is None:
        raise ValueError(f"Could not load image: {IMAGE_PATH}")

    candidates = detect_display_candidates(
        image,
        meter_type=METER_TYPE,
    )

    if not candidates:
        print("No possible display regions detected.")
        return

    print(f"Found {len(candidates)} candidates.")

    preview = image.copy()

    for index, candidate in enumerate(candidates):
        x, y, width, height = candidate["bbox"]

        print(
            f"Candidate {index + 1}: "
            f"ROI={candidate['bbox']}, "
            f"Score={candidate['score']}"
        )

        cv2.rectangle(
            preview,
            (x, y),
            (x + width, y + height),
            (0, 255, 0),
            2,
        )

        cv2.putText(
            preview,
            f"Candidate {index + 1}",
            (x, max(y - 10, 20)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (0, 255, 0),
            2,
        )

        cropped = crop_display(image, candidate["bbox"])

        cv2.imwrite(
            f"ocr-output/candidate-{index + 1}.jpg",
            cropped,
        )

    cv2.imwrite(
        "ocr-output/detection-preview.jpg",
        preview,
    )

    print("Detection previews saved to ocr-output/.")


if __name__ == "__main__":
    main()
