"""Sign-up records: email verification codes and tenant requests to join a room."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.property import Room
from app.models.user import User


class EmailVerification(Base):
    """A 6-digit code emailed to a user. Valid for 15 minutes and 5 tries."""

    __tablename__ = "email_verifications"

    verification_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), index=True
    )
    # HMAC of the code. NOT unique: two users can be sent the same 6 digits.
    code_hash: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when the code is used, or when a newer code replaces it.
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JoinRequestStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    DECLINED = "DECLINED"


class JoinRequest(Base):
    """A tenant scanned a room's sticker and is waiting for the landlord to approve.

    Approving creates the TenantAssignment; only then can the tenant see the room.
    """

    __tablename__ = "join_requests"
    __table_args__ = (
        # At most one PENDING request per tenant per room (scanning twice is harmless).
        Index(
            "uq_join_requests_pending",
            "tenant_id",
            "room_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
            sqlite_where=text("status = 'PENDING'"),
        ),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.room_id", ondelete="CASCADE"), index=True
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), index=True
    )
    status: Mapped[JoinRequestStatus] = mapped_column(
        Enum(
            JoinRequestStatus,
            native_enum=False,
            length=20,
            create_constraint=True,
            name="join_request_status",
        ),
        default=JoinRequestStatus.PENDING,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL")
    )

    room: Mapped[Room] = relationship()
    tenant: Mapped[User] = relationship(foreign_keys=[tenant_id])
