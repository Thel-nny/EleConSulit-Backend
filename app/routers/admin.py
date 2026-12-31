import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select

from app.core.clock import Now, as_utc
from app.core.deps import DbSession, require_role
from app.models import AuditLog, ReadingStatus, Role, User, UtilityRate
from app.schemas.admin import (
    AdminDeviceOut,
    AdminReadingDetail,
    AdminReadingOut,
    AlertOut,
    AuditLogOut,
    BindIn,
    DeviceCreatedOut,
    DeviceIn,
    DeviceReasonIn,
    RateIn,
    RateOut,
    ReviewIn,
    ReviewOut,
)
from app.services import device_admin, device_health, reading_review

AdminUser = Annotated[User, Depends(require_role(Role.ADMIN))]

router = APIRouter(
    prefix="/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_role(Role.ADMIN))],
)


# Readings


@router.get("/readings", response_model=list[AdminReadingOut])
def list_readings(
    db: DbSession,
    reading_status: Annotated[ReadingStatus, Query(alias="status")] = ReadingStatus.FLAGGED,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[AdminReadingOut]:
    return reading_review.list_readings(db, reading_status, limit)


@router.get("/readings/{reading_id}", response_model=AdminReadingDetail)
def get_reading(reading_id: uuid.UUID, db: DbSession) -> AdminReadingDetail:
    return reading_review.get_reading_detail(db, reading_id)


@router.post("/readings/{reading_id}/review", response_model=ReviewOut)
def review_reading(reading_id: uuid.UUID, body: ReviewIn, admin: AdminUser, db: DbSession) -> ReviewOut:
    reading, log = reading_review.review_reading(db, admin, reading_id, body)
    db.commit()
    return ReviewOut(reading=reading_review.to_admin_out(db, reading), audit_log_id=log.log_id)


# Rate table


def _rate_out(rate: UtilityRate, email: str) -> RateOut:
    return RateOut(
        id=rate.rate_id,
        provider=rate.provider,
        rate_per_kwh=rate.rate_per_kwh,
        effective_from=rate.effective_from,
        effective_to=rate.effective_to,
        updated_by_email=email,
        created_at=rate.created_at,
    )


@router.get("/rates", response_model=list[RateOut])
def list_rates(db: DbSession) -> list[RateOut]:
    rows = db.execute(
        select(UtilityRate, User.email)
        .join(User, User.user_id == UtilityRate.updated_by)
        .order_by(UtilityRate.provider, UtilityRate.effective_from.desc())
    )
    return [_rate_out(rate, email) for rate, email in rows]


@router.post("/rates", response_model=RateOut, status_code=status.HTTP_201_CREATED)
def add_rate(body: RateIn, admin: AdminUser, db: DbSession) -> RateOut:
    """Adds a rate and ends the provider's current one the day before it starts."""
    provider = body.provider.strip()
    current = db.scalar(
        select(UtilityRate)
        .where(UtilityRate.provider == provider, UtilityRate.effective_to.is_(None))
        .with_for_update()
    )
    if current is not None:
        if body.effective_from <= current.effective_from:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"A new rate must start after {current.effective_from.isoformat()}",
            )
        current.effective_to = body.effective_from - timedelta(days=1)

    rate = UtilityRate(
        provider=provider,
        rate_per_kwh=body.rate_per_kwh,
        effective_from=body.effective_from,
        updated_by=admin.user_id,
    )
    db.add(rate)
    db.flush()
    db.add(
        AuditLog(
            user_id=admin.user_id,
            action="rate.added",
            entity_type="utility_rate",
            entity_id=rate.rate_id,
            old_value=None
            if current is None
            else {"rate_id": str(current.rate_id), "rate_per_kwh": str(current.rate_per_kwh)},
            new_value={
                "provider": provider,
                "rate_per_kwh": str(rate.rate_per_kwh),
                "effective_from": rate.effective_from.isoformat(),
            },
            reason=body.reason.strip() if body.reason else None,
        )
    )
    db.commit()
    db.refresh(rate)
    return _rate_out(rate, admin.email)


# Activity log


@router.get("/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: datetime | None = None,
    entity_type: str | None = None,
) -> list[AuditLogOut]:
    """Newest first. For the next page, pass the last row's created_at as before."""
    stmt = select(AuditLog, User.email).outerjoin(User, User.user_id == AuditLog.user_id)
    if before is not None:
        stmt = stmt.where(AuditLog.created_at < before)
    if entity_type is not None:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    rows = db.execute(stmt.order_by(AuditLog.created_at.desc()).limit(limit))
    return [
        AuditLogOut(
            id=log.log_id,
            action=log.action,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            user_email=email,
            old_value=log.old_value,
            new_value=log.new_value,
            reason=log.reason,
            created_at=log.created_at,
        )
        for log, email in rows
    ]


# Devices


@router.get("/devices", response_model=list[AdminDeviceOut])
def list_devices(db: DbSession, now: Now) -> list[AdminDeviceOut]:
    return device_admin.list_devices(db, now)


@router.post("/devices", response_model=DeviceCreatedOut, status_code=status.HTTP_201_CREATED)
def register_device(body: DeviceIn, admin: AdminUser, db: DbSession, now: Now) -> DeviceCreatedOut:
    device, key = device_admin.register_device(db, admin, body)
    db.commit()
    out = device_admin.device_out(db, device.device_id, now)
    return DeviceCreatedOut(**out.model_dump(), device_key=key)


@router.post("/devices/{device_id}/bind", response_model=AdminDeviceOut)
def bind_device(
    device_id: uuid.UUID, body: BindIn, admin: AdminUser, db: DbSession, now: Now
) -> AdminDeviceOut:
    device_admin.bind_device(db, admin, device_id, body.unit_id)
    db.commit()
    return device_admin.device_out(db, device_id, now)


@router.post("/devices/{device_id}/unbind", response_model=AdminDeviceOut)
def unbind_device(
    device_id: uuid.UUID, body: DeviceReasonIn, admin: AdminUser, db: DbSession, now: Now
) -> AdminDeviceOut:
    device_admin.unbind_device(db, admin, device_id, body.reason)
    db.commit()
    return device_admin.device_out(db, device_id, now)


@router.post("/devices/{device_id}/revoke", response_model=AdminDeviceOut)
def revoke_device_key(
    device_id: uuid.UUID, body: DeviceReasonIn, admin: AdminUser, db: DbSession, now: Now
) -> AdminDeviceOut:
    device_admin.revoke_device_key(db, admin, device_id, body.reason, now)
    db.commit()
    return device_admin.device_out(db, device_id, now)


# Alerts


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(
    db: DbSession,
    which: Annotated[Literal["open", "resolved", "all"], Query(alias="status")] = "open",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[AlertOut]:
    """Newest first, with the device and the room and property it was installed in."""
    return [
        AlertOut(
            id=alert.alert_id,
            alert_type=alert.alert_type.value,
            severity=alert.severity.value,
            message=alert.message,
            details=alert.details,
            device_id=device.device_id,
            device_serial=device.serial_number,
            unit_id=room.room_id if room else None,
            unit_name=room.name if room else None,
            property_id=prop.property_id if prop else None,
            property_name=prop.name if prop else None,
            opened_at=as_utc(alert.opened_at),
            resolved_at=as_utc(alert.resolved_at) if alert.resolved_at else None,
            resolved_by_email=email,
        )
        for alert, device, room, prop, email in device_health.list_alerts(db, which, limit)
    ]
