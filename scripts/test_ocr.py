
import os
import cv2

from app.services.ocr.preprocessing import (
    load_image,
    crop_roi,
    preprocess_image
)

from app.services.ocr.recognition import (
    recognize_text
)


# IMAGE_PATH = "ocr-dataset/digital-static/1010a_jpg.jpg"
IMAGE_PATH = "ocr-dataset/digital-static/Mtr12_jpg.jpg"
# IMAGE_PATH = "ocr-dataset/digital-static/img19_jpeg.jpg"
# IMAGE_PATH = "ocr-dataset/digital-wheel/KakaoTalk_20230213_214802917_06_jpg.jpg"

# Temporary ROI coordinates.
# Change these based on your actual meter image.
# roi = (x, y, width, height)
ROI = (165, 165, 285, 130)


def main():

    # Load original image
    image = load_image(IMAGE_PATH)

    # Crop the numerical display
    cropped = crop_roi(image, ROI)

    # Generate preprocessing variations
    processed_images = preprocess_image(cropped)

    os.makedirs("ocr-output", exist_ok=True)

    print("\n========== OCR RESULTS ==========\n")

    # Test each preprocessing method
    for method, processed in processed_images.items():

        result = recognize_text(processed)

        print(f"Method: {method}")
        print(f"Recognized: {result['raw_text']}")
        print(f"Confidence: {result['confidence']}")
        print("--------------------------------")

        # Save processed image
        output_path = f"ocr-output/{method}.jpg"

        cv2.imwrite(output_path, processed)

    # Save cropped display
    cv2.imwrite(
        "ocr-output/cropped.jpg",
        cropped
    )


if __name__ == "__main__":
    main()
