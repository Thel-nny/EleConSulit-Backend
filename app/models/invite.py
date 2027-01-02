"""Emailed or texted 6-digit codes (sign-up, password reset, recovery mobile, admin sign-in) and tenant requests to join a room."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.property import Room
from app.models.user import User


class EmailCodeColumns:
    """Columns shared by every table of 6-digit codes sent by email or SMS
    (see services/accounts.py). Valid for 15 minutes and 5 tries."""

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


class EmailVerification(EmailCodeColumns, Base):
    """Code sent at sign-up to prove the email address is real."""

    __tablename__ = "email_verifications"

    verification_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class PasswordReset(EmailCodeColumns, Base):
    """Code sent from "Forgot password?". A separate table from EmailVerification so
    asking for one kind of code never cancels a pending code of the other kind."""

    __tablename__ = "password_resets"

    reset_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class MobileVerification(EmailCodeColumns, Base):
    """Code texted to a mobile number the user wants for password recovery. The number
    is copied to users.mobile only when the right code is entered."""

    __tablename__ = "mobile_verifications"

    verification_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    mobile: Mapped[str] = mapped_column(String(16))


class AdminLoginCode(EmailCodeColumns, Base):
    """Second factor for administrators: code emailed after the password is accepted.
    Admin data needs a token made after this code is checked."""

    __tablename__ = "admin_login_codes"

    code_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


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
