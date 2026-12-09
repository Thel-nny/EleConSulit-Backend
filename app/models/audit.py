import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# JSONB on Postgres (queryable), plain JSON on SQLite (tests).
JsonB = JSON().with_variant(JSONB(), "postgresql")


class AuditLog(Base):
    """Who changed what, when and why (manuscript Section 3.5.7).

    Written for reading corrections, bill entries, bills sent and payment
    confirmations. Rows are only ever inserted, never updated or deleted. On
    Postgres a trigger (migration 7f2c9e4b1a60) makes UPDATE, DELETE and TRUNCATE
    fail. Write the log row in the same transaction as the change it records.
    Never put passwords, tokens, device keys or other secrets in old/new_value.

    Example: action="reading.corrected", entity_type="meter_reading",
    old_value={"reading_kwh": "1203.5"}, new_value={"reading_kwh": "1230.5"},
    reason="OCR misread the third digit".
    """

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_entity", "entity_type", "entity_id"),)

    log_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # RESTRICT: a log must never lose who made the change. Users are deactivated, not deleted.
    # Null only for actions done by the system (e.g. the scheduled cutoff job).
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), index=True
    )
    action: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    old_value: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    new_value: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    reason: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
