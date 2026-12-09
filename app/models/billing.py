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
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UpdatedAtMixin


class BillingPeriodStatus(str, enum.Enum):
    OPEN = "OPEN"  # readings still coming in
    AWAITING_MAIN_BILL = "AWAITING_MAIN_BILL"  # cutoff passed, landlord has not entered main bill
    BILLED = "BILLED"  # bills generated


class BillingPeriod(UpdatedAtMixin, Base):
    """One billing month for one property, from cutoff to cutoff (end_date inclusive)."""

    __tablename__ = "billing_periods"
    __table_args__ = (
        UniqueConstraint("property_id", "start_date"),
        CheckConstraint("end_date >= start_date", name="period_order"),
        CheckConstraint(
            "(main_bill_amount IS NULL OR main_bill_amount >= 0)"
            " AND (main_meter_kwh IS NULL OR main_meter_kwh >= 0)"
            " AND (effective_rate_per_kwh IS NULL OR effective_rate_per_kwh >= 0)",
            name="amounts_not_negative",
        ),
    )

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
    DRAFT = "DRAFT"  # generated, landlord reviewing
    SENT = "SENT"  # sent to tenant
    PAID = "PAID"  # payment confirmed by landlord
    SUPERSEDED = "SUPERSEDED"  # replaced by a newer version (never deleted)


class Bill(UpdatedAtMixin, Base):
    """A tenant's bill for one billing period.

    Bills are never overwritten (R3.7.56). A correction creates a new row with
    version + 1 and revises_bill_id pointing at the old one, which becomes
    SUPERSEDED. The unique constraint stops the cutoff job from creating the
    same bill twice (R3.7.44).

    The readings, rate and amounts are copied into the bill, so an old bill
    still shows exactly what was charged after rates or readings change.

    electricity_charge must equal total_kwh * rate_per_kwh rounded half-up to the
    centavo; compute it with app.services.billing_math.electricity_charge.

    On Postgres, triggers (migration 7f2c9e4b1a60) also reject:
    - a billing period from another property than the tenant's room,
    - readings from another submeter than the tenant's room,
    - a revision of a bill for another tenant or period,
    - any change to the amounts once the bill is no longer DRAFT.
    """

    __tablename__ = "bills"
    __table_args__ = (
        UniqueConstraint("assignment_id", "billing_period_id", "version"),
        CheckConstraint(
            "previous_reading_kwh >= 0 AND current_reading_kwh >= 0 AND total_kwh >= 0"
            " AND rate_per_kwh >= 0 AND electricity_charge >= 0 AND total_amount >= 0",
            name="amounts_not_negative",
        ),
        # No check that total_kwh = current - previous: a meter that rolls over
        # (99990 -> 00012) is billed for the wrapped difference.
        # Version 1 is the original; every later version revises an earlier bill.
        CheckConstraint(
            "(version = 1 AND revises_bill_id IS NULL) OR (version > 1 AND revises_bill_id IS NOT NULL)",
            name="version_chain",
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
    current_reading_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("meter_readings.reading_id", ondelete="RESTRICT")
    )
    previous_reading_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    current_reading_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    total_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    rate_per_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    electricity_charge: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))  # charge + bill items

    status: Mapped[BillStatus] = mapped_column(
        Enum(BillStatus, native_enum=False, length=20, create_constraint=True, name="bill_status"),
        default=BillStatus.DRAFT,
    )
    due_date: Mapped[date | None] = mapped_column(Date)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
