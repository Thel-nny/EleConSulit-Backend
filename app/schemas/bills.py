import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel

from app.models.billing import PaymentProofStatus

# Amounts are sent as JSON strings ("1234.50"), never floats.


class BillOut(BaseModel):
    id: uuid.UUID
    unit_id: uuid.UUID
    unit_name: str
    version: int
    status: str
    period_start: date
    period_end: date
    previous_reading_kwh: Decimal
    current_reading_kwh: Decimal
    total_kwh: Decimal
    rate_per_kwh: Decimal
    electricity_charge: Decimal
    total_amount: Decimal
    due_date: date | None
    sent_at: datetime | None


class PaymentProofOut(BaseModel):
    id: uuid.UUID
    bill_id: uuid.UUID
    status: PaymentProofStatus
    content_type: str
    size_bytes: int
    uploaded_at: datetime


class PaymentProofLink(BaseModel):
    # Relative to the API's base URL. Works without an Authorization header (so an
    # <Image> or a browser can open it), only until expires_at, only for this user.
    url: str
    expires_at: datetime


class PaymentProofApprovalIn(BaseModel):
    payment_date: date


class PaymentAcknowledgmentOut(BaseModel):
    id: uuid.UUID
    bill_id: uuid.UUID
    amount: Decimal
    payment_date: date
    payer_name: str
    payee_name: str
    issued_at: datetime
