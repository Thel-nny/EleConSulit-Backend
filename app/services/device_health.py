"""Device telemetry, connection state and alerts.

Heartbeats come from the device itself (POST /v1/device/heartbeat). Thermal alerts open
and close from the reported board temperature. Alignment and tamper alerts are opened
by the image checks through open_alert().
"""

import hashlib
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import as_utc, get_now
from app.models import (
    AlertSeverity,
    AlertType,
    Device,
    DeviceAlert,
    DeviceHeartbeat,
    MeterReading,
    Property,
    Room,
    Submeter,
    User,
)
from app.db import SessionLocal
from app.schemas.devices import HeartbeatIn

ConnectionState = Literal["ONLINE", "MISSING_UPLOADS", "OFFLINE"]
Freshness = Literal["fresh", "stale", "none"]

# Telemetry fields that can be missing from a heartbeat.
TELEMETRY_FIELDS = ("battery_pct", "board_temp_c", "wifi_rssi")

# Same limits as the admin web: no heartbeat for an hour is offline, and two missed
# 30-minute captures in a row count as missing uploads.
HEARTBEAT_LIMIT = timedelta(minutes=60)
UPLOAD_LIMIT = timedelta(minutes=60)

# Board temperature that opens a thermal alert; it closes once a reading is below it again.
THERMAL_LIMIT_C = Decimal("70.0")
THERMAL_CRITICAL_C = Decimal("80.0")


def connection_state(
    last_seen_at: datetime | None, last_upload_at: datetime | None, now: datetime
) -> ConnectionState:
    # Uploads count as contact too, so cameras that don't send heartbeats aren't shown as offline.
    contacts = [t for t in (last_seen_at, last_upload_at) if t is not None]
    if not contacts or now - max(contacts) > HEARTBEAT_LIMIT:
        return "OFFLINE"
    if last_upload_at is None or now - last_upload_at > UPLOAD_LIMIT:
        return "MISSING_UPLOADS"
    return "ONLINE"


def authenticate_device(db: Session, device_key: str | None) -> Device:
    """The device whose key this is. Unknown and revoked keys get 401."""
    refused = HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Unknown or revoked device key")
    if not device_key:
        raise refused
    key_hash = hashlib.sha256(device_key.encode()).hexdigest()
    # Locked so retried heartbeats from the same device run one after another.
    device = db.scalar(select(Device).where(Device.device_key_hash == key_hash).with_for_update())
    if device is None or device.key_revoked_at is not None:
        raise refused
    return device


def _installation(db: Session, device: Device) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """The room and property the device is installed in right now."""
    if device.submeter_id is None:
        return None, None
    row = db.execute(
        select(Room.room_id, Room.property_id)
        .join(Submeter, Submeter.room_id == Room.room_id)
        .where(Submeter.submeter_id == device.submeter_id)
    ).first()
    return (row.room_id, row.property_id) if row else (None, None)


def _open_alert_of(db: Session, device: Device, alert_type: AlertType) -> DeviceAlert | None:
    return db.scalar(
        select(DeviceAlert).where(
            DeviceAlert.device_id == device.device_id,
            DeviceAlert.alert_type == alert_type,
            DeviceAlert.resolved_at.is_(None),
        )
    )


def open_alert(
    db: Session,
    device: Device,
    alert_type: AlertType,
    severity: AlertSeverity,
    message: str,
    now: datetime,
    details: dict[str, Any] | None = None,
) -> DeviceAlert:
    """Opens an alert, or updates the open one of the same type so there is never a duplicate."""
    alert = _open_alert_of(db, device, alert_type)
    if alert is not None:
        alert.severity, alert.message, alert.details = severity, message, details
        return alert
    room_id, property_id = _installation(db, device)
    alert = DeviceAlert(
        device_id=device.device_id,
        room_id=room_id,
        property_id=property_id,
        alert_type=alert_type,
        severity=severity,
        message=message,
        details=details,
        opened_at=now,
    )
    db.add(alert)
    return alert


def resolve_alert(db: Session, device: Device, alert_type: AlertType, now: datetime) -> None:
    """Closes the open alert of this type, if any, as resolved by the system."""
    alert = _open_alert_of(db, device, alert_type)
    if alert is not None:
        alert.resolved_at = now


def resolve_all_alerts(db: Session, device: Device, now: datetime, by: uuid.UUID | None = None) -> int:
    """Closes every open alert of the device. Returns how many were closed."""
    alerts = db.scalars(
        select(DeviceAlert).where(DeviceAlert.device_id == device.device_id, DeviceAlert.resolved_at.is_(None))
    ).all()
    for alert in alerts:
        alert.resolved_at, alert.resolved_by = now, by
    return len(alerts)


def record_heartbeat(db: Session, device: Device, body: HeartbeatIn, now: datetime) -> DeviceHeartbeat:
    """Saves the telemetry exactly as sent and updates the device's last-seen time. Does not commit."""
    heartbeat = DeviceHeartbeat(
        device_id=device.device_id,
        received_at=now,
        reported_at=body.reported_at,
        battery_pct=body.battery_pct,
        board_temp_c=body.board_temp_c,
        wifi_rssi=body.wifi_rssi,
        firmware_version=body.firmware_version,
    )
    db.add(heartbeat)
    device.last_seen_at = now
    resolve_alert(db, device, AlertType.OFFLINE, now)
    if body.firmware_version:
        device.firmware_version = body.firmware_version

    temp = None if body.board_temp_c is None else body.board_temp_c.quantize(Decimal("0.1"))
    if temp is not None:
        if temp >= THERMAL_LIMIT_C:
            critical = temp >= THERMAL_CRITICAL_C
            open_alert(
                db,
                device,
                AlertType.THERMAL,
                AlertSeverity.CRITICAL if critical else AlertSeverity.WARNING,
                f"Board temperature is {temp} °C",
                now,
                {"board_temp_c": str(temp)},
            )
        else:
            resolve_alert(db, device, AlertType.THERMAL, now)
    db.flush()
    return heartbeat


def latest_heartbeats(db: Session, device_ids: list[uuid.UUID]) -> dict[uuid.UUID, DeviceHeartbeat]:
    """Each device's newest heartbeat."""
    if not device_ids:
        return {}
    # Only each device's newest row is loaded, however long the history is.
    ranked = (
        select(
            DeviceHeartbeat.heartbeat_id,
            func.row_number()
            .over(partition_by=DeviceHeartbeat.device_id, order_by=DeviceHeartbeat.received_at.desc())
            .label("rank"),
        )
        .where(DeviceHeartbeat.device_id.in_(device_ids))
        .subquery()
    )
    rows = db.scalars(
        select(DeviceHeartbeat).join(ranked, ranked.c.heartbeat_id == DeviceHeartbeat.heartbeat_id).where(ranked.c.rank == 1)
    )
    return {hb.device_id: hb for hb in rows}


def open_alert_counts(db: Session, device_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    counts: dict[uuid.UUID, int] = {}
    if not device_ids:
        return counts
    for device_id in db.scalars(
        select(DeviceAlert.device_id).where(
            DeviceAlert.device_id.in_(device_ids), DeviceAlert.resolved_at.is_(None)
        )
    ):
        counts[device_id] = counts.get(device_id, 0) + 1
    return counts


def list_alerts(
    db: Session,
    which: Literal["open", "resolved", "all"],
    limit: int,
    alert_id: uuid.UUID | None = None,
) -> list[tuple[DeviceAlert, Device, Room | None, Property | None, str | None]]:
    """Alerts with their device and the room and property they were raised for, newest first."""
    stmt = (
        select(DeviceAlert, Device, Room, Property, User.email)
        .join(Device, Device.device_id == DeviceAlert.device_id)
        .outerjoin(Room, Room.room_id == DeviceAlert.room_id)
        .outerjoin(Property, Property.property_id == DeviceAlert.property_id)
        .outerjoin(User, User.user_id == DeviceAlert.resolved_by)
    )
    if alert_id is not None:
        stmt = stmt.where(DeviceAlert.alert_id == alert_id)
    if which == "open":
        stmt = stmt.where(DeviceAlert.resolved_at.is_(None))
    elif which == "resolved":
        stmt = stmt.where(DeviceAlert.resolved_at.is_not(None))
    rows = db.execute(stmt.order_by(DeviceAlert.opened_at.desc()).limit(limit))
    return [(a, d, r, p, e) for a, d, r, p, e in rows]


def freshness(at: datetime | None, limit: timedelta, now: datetime) -> Freshness:
    if at is None:
        return "none"
    return "stale" if now - as_utc(at) > limit else "fresh"


def recent_heartbeats(db: Session, device_id: uuid.UUID, limit: int = 12) -> list[DeviceHeartbeat]:
    """Newest first."""
    return list(
        db.scalars(
            select(DeviceHeartbeat)
            .where(DeviceHeartbeat.device_id == device_id)
            .order_by(DeviceHeartbeat.received_at.desc())
            .limit(limit)
        )
    )


def last_upload(db: Session, device_id: uuid.UUID) -> MeterReading | None:
    """The newest reading the server received from this device, whatever its status."""
    return db.scalar(
        select(MeterReading)
        .where(MeterReading.device_id == device_id)
        .order_by(MeterReading.received_at.desc())
        .limit(1)
    )


def missing_values(latest: DeviceHeartbeat | None) -> list[str]:
    """Telemetry fields the newest heartbeat did not include (all of them if there is none)."""
    if latest is None:
        return list(TELEMETRY_FIELDS)
    return [field for field in TELEMETRY_FIELDS if getattr(latest, field) is None]


def check_connections(db: Session, now: datetime) -> None:
    """Opens OFFLINE and MISSING_UPLOADS alerts for paired devices that went quiet, and closes
    them once the device is back. Devices that never made contact are skipped, not guessed about."""
    last_upload = (
        select(MeterReading.device_id, func.max(MeterReading.received_at).label("at"))
        .where(MeterReading.device_id.is_not(None))
        .group_by(MeterReading.device_id)
        .subquery()
    )
    rows = db.execute(
        select(Device, last_upload.c.at)
        .outerjoin(last_upload, last_upload.c.device_id == Device.device_id)
        .order_by(Device.device_id)
        .with_for_update(of=Device)
    ).all()
    for device, upload_at in rows:
        seen = as_utc(device.last_seen_at) if device.last_seen_at else None
        upload = as_utc(upload_at) if upload_at else None
        watched = device.submeter_id is not None and device.key_revoked_at is None
        state = connection_state(seen, upload, now) if watched and (seen or upload) else "ONLINE"
        if state == "OFFLINE":
            last = max(t for t in (seen, upload) if t is not None)
            open_alert(
                db, device, AlertType.OFFLINE, AlertSeverity.CRITICAL,
                "No heartbeat or upload for over an hour", now, {"last_contact_at": last.isoformat()},
            )
            resolve_alert(db, device, AlertType.MISSING_UPLOADS, now)
        elif state == "MISSING_UPLOADS":
            open_alert(
                db, device, AlertType.MISSING_UPLOADS, AlertSeverity.WARNING,
                "No meter upload for over an hour", now,
                {"last_upload_at": upload.isoformat() if upload else None},
            )
            resolve_alert(db, device, AlertType.OFFLINE, now)
        else:
            resolve_alert(db, device, AlertType.OFFLINE, now)
            resolve_alert(db, device, AlertType.MISSING_UPLOADS, now)
    db.flush()


def connection_check_job() -> None:
    """Scheduler entry point for check_connections."""
    with SessionLocal.begin() as db:
        check_connections(db, get_now())
