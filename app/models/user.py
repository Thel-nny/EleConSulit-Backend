import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, Index, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UpdatedAtMixin


class Role(str, enum.Enum):
    LANDLORD = "LANDLORD"
    TENANT = "TENANT"
    ADMIN = "ADMIN"


class User(UpdatedAtMixin, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("trim(email) <> ''", name="email_not_blank"),)

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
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


# "Ana@x.com" and "ana@x.com" are the same account. The plain unique on email does
# not catch that; this index does.
Index("uq_users_email_lower", func.lower(User.email), unique=True)
