
import cv2
import numpy as np


METER_CONFIGS = {
    "digital_wheel": {
        "min_area_ratio": 0.002,
        "max_area_ratio": 0.35,
        "min_width_ratio": 0.12,
        "min_height_ratio": 0.025,
        "aspect_min": 1.8,
        "aspect_max": 9.0,
    },
    "digital_static": {
        "min_area_ratio": 0.002,
        "max_area_ratio": 0.35,
        "min_width_ratio": 0.08,
        "min_height_ratio": 0.025,
        "aspect_min": 1.2,
        "aspect_max": 7.0,
    },
}


def calculate_iou(box_a, box_b):
    """Calculate intersection over union of two bounding boxes."""

    ax, ay, aw, ah = box_a
    bx, by, bw, bh = box_b

    x1 = max(ax, bx)
    y1 = max(ay, by)
    x2 = min(ax + aw, bx + bw)
    y2 = min(ay + ah, by + bh)

    intersection = max(0, x2 - x1) * max(0, y2 - y1)

    area_a = aw * ah
    area_b = bw * bh

    union = area_a + area_b - intersection

    return intersection / union if union > 0 else 0


def detect_display_candidates(
    image,
    meter_type,
    max_candidates=5,
):
    """
    Detect possible meter display regions.

    meter_type:
        digital_wheel
        digital_static

    Returns ranked candidates. Scores are heuristic,
    not calibrated detection probabilities.
    """

    if meter_type not in METER_CONFIGS:
        raise ValueError(f"Unsupported meter type: {meter_type}")

    if image is None or image.size == 0:
        raise ValueError("Invalid input image")

    config = METER_CONFIGS[meter_type]

    image_height, image_width = image.shape[:2]
    image_area = image_width * image_height

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    # Improve local contrast.
    clahe = cv2.createCLAHE(
        clipLimit=2.0,
        tileGridSize=(8, 8),
    )
    enhanced = clahe.apply(gray)

    # Reduce noise while preserving edges.
    blurred = cv2.bilateralFilter(
        enhanced,
        9,
        75,
        75,
    )

    edges = cv2.Canny(blurred, 40, 120)

    # Connect broken edges around display borders.
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (5, 5),
    )

    closed = cv2.morphologyEx(
        edges,
        cv2.MORPH_CLOSE,
        kernel,
    )

    contours, _ = cv2.findContours(
        closed,
        cv2.RETR_LIST,
        cv2.CHAIN_APPROX_SIMPLE,
    )

    candidates = []

    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)

        area = width * height
        area_ratio = area / image_area

        if area_ratio < config["min_area_ratio"]:
            continue

        if area_ratio > config["max_area_ratio"]:
            continue

        if width / image_width < config["min_width_ratio"]:
            continue

        if height / image_height < config["min_height_ratio"]:
            continue

        aspect_ratio = width / height

        if not (
            config["aspect_min"]
            <= aspect_ratio
            <= config["aspect_max"]
        ):
            continue

        contour_area = cv2.contourArea(contour)

        rectangularity = contour_area / area if area else 0

        # Reject extremely irregular regions.
        if rectangularity < 0.35:
            continue

        # Prefer aspect ratios around the middle of
        # the allowed range, without requiring an exact ratio.
        aspect_mid = (
            config["aspect_min"] + config["aspect_max"]
        ) / 2

        aspect_score = max(
            0,
            1 - abs(aspect_ratio - aspect_mid) / aspect_mid
        )

        # Prefer reasonably sized display regions.
        size_score = min(area_ratio / 0.08, 1.0)

        score = (
            0.55 * rectangularity
            + 0.25 * aspect_score
            + 0.20 * size_score
        )

        candidates.append({
            "bbox": (x, y, width, height),
            "score": round(score, 4),
            "aspect_ratio": round(aspect_ratio, 2),
            "rectangularity": round(rectangularity, 2),
        })

    # Highest scoring candidates first.
    candidates.sort(
        key=lambda item: item["score"],
        reverse=True,
    )

    # Remove overlapping duplicate detections.
    filtered = []

    for candidate in candidates:
        duplicate = any(
            calculate_iou(
                candidate["bbox"],
                existing["bbox"],
            ) > 0.80
            for existing in filtered
        )

        if not duplicate:
            filtered.append(candidate)

        if len(filtered) >= max_candidates:
            break

    return filtered


def crop_display(image, bbox, padding_ratio=0.05):
    """Crop a detected display with additional padding."""

    x, y, width, height = bbox

    image_height, image_width = image.shape[:2]

    pad_x = int(width * padding_ratio)
    pad_y = int(height * padding_ratio)

    x1 = max(0, x - pad_x)
    y1 = max(0, y - pad_y)

    x2 = min(image_width, x + width + pad_x)
    y2 = min(image_height, y + height + pad_y)

    cropped = image[y1:y2, x1:x2]

    if cropped.size == 0:
        raise ValueError("Detected display produced an empty crop")

    return cropped
