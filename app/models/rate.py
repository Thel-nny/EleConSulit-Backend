import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Numeric, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UpdatedAtMixin


class UtilityRate(UpdatedAtMixin, Base):
    """Admin-maintained rate per kWh for a utility provider and date range.

    Used to compute bills and forecasts until the landlord enters the main-meter
    bill for the period; after that, the effective rate (main bill amount divided
    by main-meter kWh) is used instead.

    On Postgres, migration 7f2c9e4b1a60 rejects two rates for the same provider
    whose [effective_from, effective_to] ranges overlap.
    """

    __tablename__ = "utility_rates"
    __table_args__ = (
        CheckConstraint("rate_per_kwh >= 0", name="rate_not_negative"),
        CheckConstraint("effective_to IS NULL OR effective_to >= effective_from", name="range_order"),
    )

    rate_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(80), index=True)  # e.g. "MORE Power"
    # 4 decimals: provider rates are like 14.2537 PHP/kWh; rounding to 2 skews every bill.
    rate_per_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)  # null = still current
    # When a new rate is added, the endpoint must set effective_to on the previous one
    # (no overlapping ranges for the same provider; Postgres enforces this).
    updated_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT")
    )  # the admin who entered it
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
