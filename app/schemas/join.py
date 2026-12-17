import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models import JoinRequestStatus


class JoinCodeIn(BaseModel):
    """A code from a room's QR sticker, scanned or typed ('abcd-2345' is fine)."""

    code: str = Field(min_length=8, max_length=20)


class RoomPreview(BaseModel):
    """Shown on the "Room found" screen. No ids: the code is enough to identify the room."""

    room_name: str
    property_name: str


class JoinCodeOut(BaseModel):
    """Returned once, when the landlord makes or replaces a sticker. Never retrievable again."""

    room_id: uuid.UUID
    room_name: str
    property_name: str
    code: str  # formatted for printing: ABCD-2345
    qr_payload: str  # what the QR encodes: eleconsulit://join?code=ABCD2345


class JoinRequestOut(BaseModel):
    id: uuid.UUID
    status: JoinRequestStatus
    room_id: uuid.UUID
    room_name: str
    property_name: str
    tenant_name: str
    tenant_email: str
    created_at: datetime
    decided_at: datetime | None
