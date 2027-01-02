from pydantic import BaseModel, Field

class readings(BaseModel):
    reading_id: str
    captured_at: str
    reading_kwh: float
    status: str
    source: str