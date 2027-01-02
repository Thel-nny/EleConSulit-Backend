import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.models.billing import PaymentProofStatus

# Amounts are sent as JSON strings ("1234.50"), never floats.

MAX_OVERHEADS = 5 #list of overheads per bill
OVERHEAD_REASON_MAX = 20  # max characters per overhead reason


class BillOverheadOut(BaseModel):
    reason: str
    amount_per_kwh: Decimal | None


class BillOut(BaseModel):
    id: uuid.UUID
    unit_id: uuid.UUID
    unit_name: str
    version: int
    status: str
    period_start: date
    period_end: date
    previous_reading_kwh: Decimal | None
    current_reading_kwh: Decimal | None
    total_kwh: Decimal | None
    rate_per_kwh: Decimal | None
    electricity_charge: Decimal | None
    total_amount: Decimal | None
    due_date: date | None
    sent_at: datetime | None
    provider_rate_per_kwh: Decimal | None = None
    # The landlord's reasons for charging more than the provider (empty if none given).
    overheads: list[BillOverheadOut] = []
    revises_bill_id: uuid.UUID | None = None
    is_latest_version: bool = True


#Landlord: readings to bill from, and sending bills


class UnitReadingOut(BaseModel):
    """One room in GET /v1/billing-periods/{id}/readings."""

    unit_id: uuid.UUID
    assignment_id: uuid.UUID
    period_start: date
    period_end: date
    unit_name: str
    tenant_name: str
    tenant_contact: str | None  # the tenant's verified mobile, if they added one
    previous_kwh: Decimal | None  # where this bill starts: last bill's reading, else the meter's start
    current_kwh: Decimal | None  # latest accepted camera reading in the period; null if none yet
    captured_at: datetime | None  # when that photo was taken
    reading_error: str | None  # why current_kwh is missing
    bill_status: Literal["NOT_SENT", "SENT", "PENDING_READING", "DRAFT"]
    bill_id: uuid.UUID | None  # the sent bill, if any


class CycleReadingsOut(BaseModel):
    cycle_id: uuid.UUID
    start_date: date
    end_date: date  # the cutoff
    # The day the latest readings are from: the cutoff once it has passed, else today.
    # A bill sent now covers start_date to reading_date.
    reading_date: date
    provider: str
    provider_rate: Decimal | None
    units: list[UnitReadingOut]


ReasonText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=OVERHEAD_REASON_MAX)]
Kwh = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=3)]
Rate = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
LandlordRate = Annotated[Decimal, Field(gt=0, le=Decimal("99.99"), max_digits=4, decimal_places=2)]


class MainBillIn(BaseModel):
    main_bill_amount: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    main_meter_kwh: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=3)]


class OverheadIn(BaseModel):
    reason: ReasonText
    amount_per_kwh: Rate | None = None


class UnitBillIn(BaseModel):
    """One room's bill. Readings are optional: leave them out to use the camera's."""

    unit_id: uuid.UUID
    assignment_id: uuid.UUID | None = None
    previous_kwh: Kwh | None = None
    current_kwh: Kwh | None = None  # typed by the landlord when the camera misread or had no reading


class IssueBillsIn(BaseModel):
    """POST /v1/billing-periods/{id}/bills: the same rate, reasons and due date for every
    room listed; each room's amount comes from its own readings."""

    landlord_rate: LandlordRate
    provider_rate: Rate | None = None
    due_date: date
    overheads: list[OverheadIn] = Field(default=[], max_length=MAX_OVERHEADS)
    bills: list[UnitBillIn] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _one_bill_per_room(self) -> "IssueBillsIn":
        ids = [(b.unit_id, b.assignment_id) for b in self.bills]
        if len(ids) != len(set(ids)):
            raise ValueError("Each room tenancy can only appear once")
        return self


class ReceiptOut(BaseModel):
    receipt_number: str
    bill_id: uuid.UUID
    amount: Decimal
    payment_date: date
    payer_name: str
    payee_name: str
    issued_at: datetime
    disclaimer: str


class PaymentProofOut(BaseModel):
    id: uuid.UUID
    bill_id: uuid.UUID
    status: PaymentProofStatus
    content_type: str
    size_bytes: int
    uploaded_at: datetime
    review_status: Literal["SUBMITTED", "APPROVED", "REJECTED"]
    rejection_note: str | None
    reviewed_at: datetime | None


class PaymentProofDecisionIn(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    note: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _rejection_needs_note(self) -> "PaymentProofDecisionIn":
        if self.decision == "REJECT" and not (self.note or "").strip():
            raise ValueError("A rejection note is required")
        self.note = (self.note or "").strip() or None
        return self


class BillRevisionIn(BaseModel):
    current_reading_kwh: Kwh
    rate_per_kwh: LandlordRate
    provider_rate_per_kwh: Rate | None = None
    due_date: date | None = None
    overheads: list[OverheadIn] = Field(default=[], max_length=MAX_OVERHEADS)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class IssuedBillOut(BaseModel):
    unit_id: uuid.UUID
    bill_id: uuid.UUID
    total_amount: Decimal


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
