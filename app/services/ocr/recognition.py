import pytesseract
from pytesseract import Output


def configure_tesseract():
    """Configure the Tesseract executable."""

    # Uncomment and configure this for Windows
    pytesseract.pytesseract.tesseract_cmd = (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    )


def recognize_text(image, psm: int = 13):
    """Extract numerical text and confidence information."""

    config = (
        f"--oem 3 --psm {psm} "
        "-c tessedit_char_whitelist=0123456789."
    )

    data = pytesseract.image_to_data(
        image,
        config=config,
        output_type=Output.DICT
    )

    recognized_text = []
    confidences = []


    for text, confidence in zip(
        data["text"],
        data["conf"]
    ):
        text = text.strip()

        try:
            confidence = float(confidence)
        except (ValueError, TypeError):
            continue

        if text and confidence >= 0:
            recognized_text.append(text)
            confidences.append(confidence)

    raw_text = "".join(recognized_text)

    average_confidence = (
        sum(confidences) / len(confidences)
        if confidences else 0.0
    )

    return {
        "raw_text": raw_text,
        "confidence": round(average_confidence, 2),
        "recognized_parts": recognized_text
    }
