import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class BillingPeriodStatus(str, enum.Enum):
    OPEN = "OPEN"  # readings still coming in
    AWAITING_MAIN_BILL = "AWAITING_MAIN_BILL"  # cutoff passed, landlord has not entered main bill
    BILLED = "BILLED"  # bills generated


class BillingPeriod(Base):
    """One billing month for one property, from cutoff to cutoff."""

    __tablename__ = "billing_periods"
    __table_args__ = (UniqueConstraint("property_id", "start_date"),)

    billing_period_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("properties.property_id", ondelete="RESTRICT"), index=True
    )
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    # Entered by the landlord from the utility's bill for the whole property.
    main_bill_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    main_meter_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    main_bill_photo_url: Mapped[str | None] = mapped_column(String(255))  # R3.7.59
    # main_bill_amount / main_meter_kwh once entered; until then bills use utility_rates.
    effective_rate_per_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    utility_rate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("utility_rates.rate_id", ondelete="RESTRICT")
    )  # the admin rate used when no main bill was entered
    status: Mapped[BillingPeriodStatus] = mapped_column(
        Enum(BillingPeriodStatus, native_enum=False, length=20, create_constraint=True, name="billing_period_status"),
        default=BillingPeriodStatus.OPEN,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BillStatus(str, enum.Enum):
    PENDING_READING = "PENDING_READING"
    OVERDUE = "OVERDUE"
    DRAFT = "DRAFT"  # generated, landlord reviewing
    SENT = "SENT"  # sent to tenant
    PAID = "PAID"  # payment confirmed by landlord
    SUPERSEDED = "SUPERSEDED"  # replaced by a newer version (never deleted)
    REVISED = "REVISED"  # approved correction; the original SENT/PAID row remains unchanged


class PaymentProofStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class Bill(Base):
    """A tenant's bill for one billing period.

    Bills are never overwritten (R3.7.56). A correction creates a new row with
    version + 1 and revises_bill_id pointing at the old one. Only replaced
    drafts become SUPERSEDED. The unique constraint stops the cutoff job from creating the
    same bill twice (R3.7.44).

    The readings, rate and amounts are copied into the bill, so an old bill
    still shows exactly what was charged after rates or readings change.
    """

    __tablename__ = "bills"
    __table_args__ = (
        UniqueConstraint("assignment_id", "billing_period_id", "version"),
        CheckConstraint(
            "(status = 'PENDING_READING' AND total_kwh IS NULL AND total_amount IS NULL "
            "AND electricity_charge IS NULL) OR (status <> 'PENDING_READING' AND "
            "previous_reading_kwh IS NOT NULL AND current_reading_id IS NOT NULL AND "
            "current_reading_kwh IS NOT NULL AND total_kwh IS NOT NULL AND "
            "(status = 'DRAFT' OR (rate_per_kwh IS NOT NULL AND electricity_charge IS NOT NULL "
            "AND total_amount IS NOT NULL)))", name="billing_snapshot",
        ),
    )

    bill_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # RESTRICT everywhere: bills must never disappear because something else was deleted.
    assignment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenant_assignments.assignment_id", ondelete="RESTRICT"), index=True
    )
    billing_period_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("billing_periods.billing_period_id", ondelete="RESTRICT"), index=True
    )
    version: Mapped[int] = mapped_column(SmallInteger, default=1)
    revises_bill_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bills.bill_id", ondelete="RESTRICT")
    )

    # Snapshot of how the amount was computed.
    # previous_reading_id is null for a tenant's first bill (uses the submeter's initial reading).
    previous_reading_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("meter_readings.reading_id", ondelete="RESTRICT")
    )
    current_reading_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("meter_readings.reading_id", ondelete="RESTRICT")
    )
    previous_reading_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    current_reading_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    total_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    rate_per_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))  # the landlord's rate, as charged
    # The utility provider's rate shown next to it, so the tenant can compare (may be unknown).
    provider_rate_per_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    electricity_charge: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))  # charge + bill items
    # Last day this bill covers. Null = the period's cutoff. Earlier when the landlord
    # billed before the cutoff, using the latest reading so far.
    period_end: Mapped[date | None] = mapped_column(Date)

    status: Mapped[BillStatus] = mapped_column(
        Enum(BillStatus, native_enum=False, length=20, create_constraint=True, name="bill_status"),
        default=BillStatus.DRAFT,
    )
    due_date: Mapped[date | None] = mapped_column(Date)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BillOverhead(Base):
    """A short reason the landlord gives for charging more than the provider's rate
    (e.g. "Common area lights"). Up to 5 per bill, shown to the tenant on the bill.
    Explanatory only: the bill's amount is always total_kwh x rate_per_kwh."""

    __tablename__ = "bill_overheads"
    __table_args__ = (UniqueConstraint("bill_id", "position"),)

    overhead_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    bill_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bills.bill_id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(SmallInteger)  # 1-5, the order the landlord entered them
    reason: Mapped[str] = mapped_column(String(20))
    amount_per_kwh: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))  # optional ₱/kWh it adds


class PaymentProof(Base):
    """A photo or PDF the tenant uploads to show they paid a bill.

    The file is stored privately under settings.upload_dir (never served as a static
    file) under a random name. It can only be downloaded through a short-lived signed
    link, which only the bill's tenant and the property's landlord can get (never an
    administrator). See app/services/landlord-billing/payment_proofs.py.
    """

    __tablename__ = "payment_proofs"

    proof_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # RESTRICT: proof of payment must not disappear with something else.
    bill_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bills.bill_id", ondelete="RESTRICT"), index=True)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.user_id", ondelete="RESTRICT"))
    # Path inside settings.upload_dir, e.g. "payment_proofs/<uuid>.jpg". Never sent to clients.
    storage_key: Mapped[str] = mapped_column(String(255), unique=True)
    content_type: Mapped[str] = mapped_column(String(50))
    size_bytes: Mapped[int] = mapped_column(Integer)
    status: Mapped[PaymentProofStatus] = mapped_column(
        Enum(
            PaymentProofStatus,
            native_enum=False,
            length=10,
            create_constraint=True,
            name="payment_proof_status",
        ),
        default=PaymentProofStatus.PENDING,
        server_default=PaymentProofStatus.PENDING.value,
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.user_id", ondelete="RESTRICT"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payment_date: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    review_status: Mapped[str] = mapped_column(String(20), default="SUBMITTED")
    rejection_note: Mapped[str | None] = mapped_column(String(255))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.user_id", ondelete="RESTRICT"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentAcknowledgment(Base):
    """Immutable snapshot of a payment acknowledgment issued after proof approval."""

    __tablename__ = "payment_acknowledgments"
    __table_args__ = (
        UniqueConstraint("bill_id"),
        UniqueConstraint("proof_id"),
    )

    acknowledgment_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    bill_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bills.bill_id", ondelete="RESTRICT"))
    proof_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payment_proofs.proof_id", ondelete="RESTRICT"))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    payment_date: Mapped[date] = mapped_column(Date)
    payer_name: Mapped[str] = mapped_column(String(201))
    payee_name: Mapped[str] = mapped_column(String(201))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    disclaimer: Mapped[str] = mapped_column(String(255))
