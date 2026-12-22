import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Role(str, enum.Enum):
    LANDLORD = "LANDLORD"
    TENANT = "TENANT"
    ADMIN = "ADMIN"


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    # Philippine mobile as +639XXXXXXXXX, for password recovery by SMS. Only set once the
    # user has entered a code texted to it (see MobileVerification), so it is always verified.
    mobile: Mapped[str | None] = mapped_column(String(16), unique=True)
    # None until the user enters the 6-digit code sent to their email.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the password is reset. Tokens issued before this moment are refused
    # (app/core/deps.py), which signs the account out on every other device.
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # native_enum=False: stored as VARCHAR + CHECK constraint, so adding a role later
    # is a normal migration instead of ALTER TYPE.
    role: Mapped[Role] = mapped_column(
        Enum(Role, native_enum=False, length=20, create_constraint=True, name="user_role")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    @property
    def display_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()
