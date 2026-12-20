import cv2
import re
from functools import lru_cache
from threading import Lock


_ocr_lock = Lock()


@lru_cache(maxsize=1)
def _load_ocr():
    from paddleocr import PaddleOCR

    return PaddleOCR(
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        device="cpu",
    )


def recognize_text_paddle(image):
    """
    Recognize numerical meter readings using PaddleOCR.
    Accepts grayscale, binary, or BGR images.
    """

    # Convert grayscale images to 3-channel BGR.
    if len(image.shape) == 2:
        image = cv2.cvtColor(
            image,
            cv2.COLOR_GRAY2BGR
        )

    # Handle images with a single channel.
    elif len(image.shape) == 3 and image.shape[2] == 1:
        image = cv2.cvtColor(
            image,
            cv2.COLOR_GRAY2BGR
        )

    with _ocr_lock:
        results = _load_ocr().predict(image)

    recognized_parts = []
    confidences = []

    for result in results:
        texts = result.get("rec_texts", [])
        scores = result.get("rec_scores", [])

        for text, score in zip(texts, scores):

            cleaned = re.sub(
                r"[^0-9.]",
                "",
                str(text)
            )

            if cleaned:
                recognized_parts.append(cleaned)
                confidences.append(float(score))

    raw_text = "".join(recognized_parts)

    average_confidence = (
        sum(confidences) / len(confidences) * 100
        if confidences else 0.0
    )

    return {
        "raw_text": raw_text,
        "confidence": round(average_confidence, 2),
        "recognized_parts": recognized_parts
    }
