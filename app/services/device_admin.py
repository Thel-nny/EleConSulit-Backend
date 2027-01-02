import hashlib
import secrets
import uuid
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.models import AuditLog, Device, DeviceAlert, MeterReading, Property, Room, Submeter, User
from app.schemas.admin import AdminDeviceOut, AdminUnitOut, DeviceIn
from app.services import device_health


def new_device_key() -> tuple[str, str]:
    """A random key for the ESP32 and the SHA-256 hex digest that is stored."""
    key = secrets.token_urlsafe(32)
    return key, hashlib.sha256(key.encode()).hexdigest()


def list_devices(db: Session, now: datetime, device_id: uuid.UUID | None = None) -> list[AdminDeviceOut]:
    last_upload = (
        select(MeterReading.device_id, func.max(MeterReading.received_at).label("last_upload_at"))
        .where(MeterReading.device_id.is_not(None))
        .group_by(MeterReading.device_id)
        .subquery()
    )
    stmt = (
        select(Device, Room, Property, last_upload.c.last_upload_at)
        .outerjoin(Submeter, Submeter.submeter_id == Device.submeter_id)
        .outerjoin(Room, Room.room_id == Submeter.room_id)
        .outerjoin(Property, Property.property_id == Room.property_id)
        .outerjoin(last_upload, last_upload.c.device_id == Device.device_id)
        .order_by(Device.serial_number)
    )
    if device_id is not None:
        stmt = stmt.where(Device.device_id == device_id)
    rows = db.execute(stmt).all()
    ids = [device.device_id for device, *_ in rows]
    heartbeats = device_health.latest_heartbeats(db, ids)
    alerts = device_health.open_alert_counts(db, ids)
    out = []
    for device, room, prop, last_upload_at in rows:
        hb = heartbeats.get(device.device_id)
        last_seen = as_utc(device.last_seen_at) if device.last_seen_at else None
        last_upload = as_utc(last_upload_at) if last_upload_at else None
        out.append(
            AdminDeviceOut(
                id=device.device_id,
                serial_number=device.serial_number,
                unit_id=room.room_id if room else None,
                unit_name=room.name if room else None,
                property_name=prop.name if prop else None,
                firmware_version=device.firmware_version,
                key_revoked=device.key_revoked_at is not None,
                last_seen_at=last_seen,
                last_upload_at=last_upload,
                connection_state=device_health.connection_state(last_seen, last_upload, now),
                battery_pct=hb.battery_pct if hb else None,
                board_temp_c=hb.board_temp_c if hb else None,
                wifi_rssi=hb.wifi_rssi if hb else None,
                telemetry_at=as_utc(hb.received_at) if hb else None,
                open_alerts=alerts.get(device.device_id, 0),
            )
        )
    return out


def list_units(db: Session) -> list[AdminUnitOut]:
    rows = db.execute(
        select(Room, Property, Submeter, Device)
        .join(Property, Property.property_id == Room.property_id)
        .outerjoin(Submeter, Submeter.room_id == Room.room_id)
        .outerjoin(Device, Device.submeter_id == Submeter.submeter_id)
        .order_by(Property.name, Room.name)
    )
    return [
        AdminUnitOut(
            unit_id=room.room_id,
            unit_name=room.name,
            property_id=prop.property_id,
            property_name=prop.name,
            has_submeter=submeter is not None,
            device_id=device.device_id if device else None,
            device_serial=device.serial_number if device else None,
        )
        for room, prop, submeter, device in rows
    ]


def device_out(db: Session, device_id: uuid.UUID, now: datetime) -> AdminDeviceOut:
    return list_devices(db, now, device_id)[0]


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail=detail)


def _locked_device(db: Session, device_id: uuid.UUID) -> Device:
    # Lock the row so two admins cannot change the same device at once.
    device = db.scalar(select(Device).where(Device.device_id == device_id).with_for_update())
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    return device


def _pairing(db: Session, submeter_id: uuid.UUID | None) -> dict[str, Any] | None:
    """The submeter and room a device is paired with, for audit records and messages."""
    if submeter_id is None:
        return None
    room = db.scalar(select(Room).join(Submeter).where(Submeter.submeter_id == submeter_id))
    return {
        "submeter_id": str(submeter_id),
        "unit_id": str(room.room_id) if room else None,
        "unit_name": room.name if room else None,
    }


def _audit(
    db: Session,
    admin: User,
    action: str,
    device: Device,
    old_value: dict[str, Any] | None,
    new_value: dict[str, Any] | None,
    reason: str | None = None,
) -> None:
    db.add(
        AuditLog(
            user_id=admin.user_id,
            action=action,
            entity_type="device",
            entity_id=device.device_id,
            old_value=old_value,
            new_value=new_value,
            reason=reason,
        )
    )


def register_device(db: Session, admin: User, body: DeviceIn) -> tuple[Device, str]:
    """Adds an unpaired device. Returns the raw key, which is never stored or shown again."""
    serial = body.serial_number  # already upper case (DeviceIn)
    if db.scalar(select(Device).where(func.upper(Device.serial_number) == serial)) is not None:
        raise _conflict(f"A device with serial number {serial} is already registered")

    key, key_hash = new_device_key()
    device = Device(serial_number=serial, device_key_hash=key_hash, firmware_version=body.firmware_version)
    db.add(device)
    try:
        db.flush()
    except IntegrityError:  # another admin registered the same serial at the same moment
        db.rollback()
        raise _conflict(f"A device with serial number {serial} is already registered") from None
    _audit(
        db,
        admin,
        "device.registered",
        device,
        None,
        {"serial_number": serial, "firmware_version": body.firmware_version},
    )
    return device, key


def bind_device(db: Session, admin: User, device_id: uuid.UUID, unit_id: uuid.UUID) -> Device:
    """Pairs a device with the unit's submeter. A conflict keeps the original pairing."""
    device = _locked_device(db, device_id)
    if device.key_revoked_at is not None:
        raise _conflict("This device's key is revoked, so it cannot be paired")
    if device.submeter_id is not None:
        current = _pairing(db, device.submeter_id) or {}
        raise _conflict(f"This device is already paired with {current.get('unit_name')}. Unpair it first")

    submeter = db.scalar(select(Submeter).where(Submeter.room_id == unit_id).with_for_update())
    if submeter is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="This unit has no submeter set up")
    taken = db.scalar(select(Device).where(Device.submeter_id == submeter.submeter_id))
    if taken is not None:
        raise _conflict(f"This unit already has device {taken.serial_number}. Unpair it first")

    device.submeter_id = submeter.submeter_id
    try:
        db.flush()
    except IntegrityError:  # another device was paired with this submeter at the same moment
        db.rollback()
        raise _conflict("This unit was just paired with another device. Reload and try again") from None
    _audit(db, admin, "device.bound", device, None, _pairing(db, submeter.submeter_id))
    return device


def unbind_device(db: Session, admin: User, device_id: uuid.UUID, reason: str) -> Device:
    device = _locked_device(db, device_id)
    if device.submeter_id is None:
        raise _conflict("This device is not paired with a unit")
    old = _pairing(db, device.submeter_id)
    device.submeter_id = None
    _audit(db, admin, "device.unbound", device, old, None, reason)
    db.flush()
    return device


def reissue_device_key(db: Session, admin: User, device_id: uuid.UUID, reason: str) -> tuple[Device, str]:
    """Gives the device a new key and clears a revoke, so the same board can be used again.
    The old key stops working at once. Returns the raw key, shown only once."""
    device = _locked_device(db, device_id)
    was_revoked = device.key_revoked_at is not None
    key, device.device_key_hash = new_device_key()
    device.key_revoked_at = None
    _audit(
        db,
        admin,
        "device.key_reissued",
        device,
        {"key_revoked": was_revoked},
        {"key_revoked": False},
        reason,
    )
    db.flush()
    return device, key


def revoke_device_key(db: Session, admin: User, device_id: uuid.UUID, reason: str, now: datetime) -> Device:
    """Stops the key from working and frees the unit for a replacement device."""
    device = _locked_device(db, device_id)
    if device.key_revoked_at is not None:
        raise _conflict("This device's key is already revoked")
    old = {"key_revoked": False, "pairing": _pairing(db, device.submeter_id)}
    device.key_revoked_at = now
    device.submeter_id = None
    # A revoked device can't report recovery, so its alerts are closed here.
    device_health.resolve_all_alerts(db, device, now, admin.user_id)
    _audit(db, admin, "device.key_revoked", device, old, {"key_revoked": True, "pairing": None}, reason)
    db.flush()
    return device


def resolve_alert(db: Session, admin: User, alert_id: uuid.UUID, reason: str, now: datetime) -> DeviceAlert:
    """Closes an alert by hand, e.g. after the device was fixed on site."""
    alert = db.scalar(select(DeviceAlert).where(DeviceAlert.alert_id == alert_id).with_for_update())
    if alert is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Alert not found")
    if alert.resolved_at is not None:
        raise _conflict("This alert is already resolved")
    alert.resolved_at, alert.resolved_by = now, admin.user_id
    db.add(
        AuditLog(
            user_id=admin.user_id,
            action="device_alert.resolved",
            entity_type="device_alert",
            entity_id=alert.alert_id,
            old_value={"resolved": False},
            new_value={"resolved": True, "alert_type": alert.alert_type.value},
            reason=reason,
        )
    )
    db.flush()
    return alert
