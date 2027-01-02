# Import every model here so Alembic autogenerate can see it.
from app.models.audit import AuditLog
from app.models.billing import (
    Bill,
    BillingPeriod,
    BillingPeriodStatus,
    BillOverhead,
    BillStatus,
    PaymentAcknowledgment,
    PaymentProof,
    PaymentProofStatus,
)

from app.models.device import Device
from app.models.invite import (
    EmailVerification,
    JoinRequest,
    JoinRequestStatus,
    MobileVerification,
    PasswordReset,
)
from app.models.property import MeterType, Property, Room, Submeter, TenantAssignment
from app.models.rate import UtilityRate
from app.models.reading import (
    Forecast,
    ForecastStatus,
    MeterReading,
    ReadingSource,
    ReadingStatus,
)
from app.models.user import Role, User

__all__ = [
    "AuditLog",
    "Bill",
    "BillOverhead",
    "BillStatus",
    "BillingPeriod",
    "BillingPeriodStatus",
    "Device",
    "EmailVerification",
    "Forecast",
    "ForecastStatus",
    "JoinRequest",
    "JoinRequestStatus",
    "MeterReading",
    "MeterType",
    "MobileVerification",
    "PaymentAcknowledgment",
    "PasswordReset",
    "PaymentProof",
    "PaymentProofStatus",
    "Property",
    "ReadingSource",
    "ReadingStatus",
    "Role",
    "Room",
    "Submeter",
    "TenantAssignment",
    "User",
    "UtilityRate",
]
