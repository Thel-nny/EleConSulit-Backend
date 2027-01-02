import uuid

from pydantic import BaseModel, Field


class OCRBoundingBox(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int


class OCRReading(BaseModel):
    raw_text: str
    confidence: float = Field(ge=0, le=100)
    recognized_parts: list[str]


class OCRDetection(BaseModel):
    index: int
    bbox: OCRBoundingBox
    detection_confidence: float = Field(ge=0, le=1)
    readings: dict[str, OCRReading]


class OCRProcessResponse(BaseModel):
    image_width: int = Field(gt=0)
    image_height: int = Field(gt=0)
    detections: list[OCRDetection]


class OCRProcessSavedResponse(OCRProcessResponse):
    reading_id: uuid.UUID
    reading_status: str
    flag_reason: str | None
