import cv2

def load_image(image_path: str):
    """Load an image from the specified path."""

    image = cv2.imread(image_path)

    if image is None:
        raise ValueError(
            f"Unable to load image: {image_path}"
        )

    return image


def crop_roi(image, roi: tuple):
    """
    Crop the numerical portion of the detected meter display.

    ROI = (x, y, width, height)

    Automatically clamps coordinates to image boundaries.
    """

    x, y, width, height = roi

    image_height, image_width = image.shape[:2]

    # Clamp starting coordinates
    x1 = max(0, min(x, image_width))
    y1 = max(0, min(y, image_height))

    # Clamp ending coordinates
    x2 = max(0, min(x + width, image_width))
    y2 = max(0, min(y + height, image_height))

    # Check if the resulting crop is valid
    if x2 <= x1 or y2 <= y1:
        raise ValueError(
            f"Invalid ROI after clamping. "
            f"Image dimensions: {image_width}x{image_height}, "
            f"ROI: {roi}"
        )

    return image[y1:y2, x1:x2].copy()

def preprocess_image(image):
    """Generate different processed versions of the meter display."""

    # 1. Convert to grayscale
    gray = cv2.cvtColor(
        image,
        cv2.COLOR_BGR2GRAY
    )

    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    

    # 2. Enlarge image
    resized = cv2.resize(
        gray,
        None,
        fx=3,
        fy=3,
        interpolation=cv2.INTER_CUBIC
    )


    # 3. Improve local contrast
    clahe = cv2.createCLAHE(
        clipLimit=2.0,
        tileGridSize=(8, 8)
    )

    enhanced = clahe.apply(resized)
    

    # 4. Otsu thresholding
    _, otsu = cv2.threshold(
            enhanced,
            0,
            255,
            cv2.THRESH_BINARY + cv2.THRESH_OTSU,
        )

    # 5. Adaptive thresholding
    adaptive = cv2.adaptiveThreshold(
            enhanced,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            11,
        )

    # 6. Add border for OCR
    results = {
        "grayscale": resized,
        "enhanced": enhanced,
        "otsu": otsu,
        "adaptive": adaptive
    }

    results = {
        name: cv2.copyMakeBorder(
            img,
            20, 20, 20, 20,
            cv2.BORDER_CONSTANT,
            value=255
        )
        for name, img in results.items()
    }

    return results
