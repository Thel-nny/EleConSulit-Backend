import hashlib
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.main import app
from app.models import (
    AlertSeverity,
    AuditLog,
    AlertType,
    Device,
    DeviceAlert,
    DeviceHeartbeat,
    MeterReading,
    MeterType,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
)
from app.services import device_health
from tests.conftest import auth_header, make_user

ADMIN = "admin@test.local"
KEY = "test-device-key-1"
T0 = datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock():
    c = Clock()
    app.dependency_overrides[get_now] = lambda: c.now
    yield c
    app.dependency_overrides.pop(get_now, None)


@dataclass
class World:
    device: Device
    room1: Room
    room2: Room
    prop: Property


def add_submeter(room: Room) -> Submeter:
    return Submeter(
        room=room,
        meter_type=MeterType.DIGITAL_WHEEL,
        num_digits=5,
        decimal_places=1,
        max_load_kw=Decimal("3.00"),
        initial_reading_kwh=Decimal("1000.000"),
        initial_reading_date=date(2026, 12, 1),
    )


@pytest.fixture
def world(db: Session, clock: Clock) -> World:
    make_user(db, ADMIN, Role.ADMIN)
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    prop = Property(landlord_id=landlord.user_id, name="Demo House", address="Iloilo City")
    room1, room2 = Room(property=prop, name="Room 1"), Room(property=prop, name="Room 2")
    sub1, sub2 = add_submeter(room1), add_submeter(room2)
    db.add_all([prop, room1, room2, sub1, sub2])
    db.flush()
    device = Device(
        submeter_id=sub1.submeter_id,
        serial_number="ESP-0001",
        device_key_hash=hashlib.sha256(KEY.encode()).hexdigest(),
    )
    db.add(device)
    db.commit()
    return World(device, room1, room2, prop)


def beat(client: TestClient, key: str | None = KEY, **body):
    headers = {"X-Device-Key": key} if key is not None else {}
    return client.post("/v1/device/heartbeat", headers=headers, json=body)


def device_row(client: TestClient) -> dict:
    return client.get("/v1/admin/devices", headers=auth_header(client, ADMIN)).json()[0]


def alerts(client: TestClient, which: str = "open") -> list[dict]:
    res = client.get(f"/v1/admin/alerts?status={which}", headers=auth_header(client, ADMIN))
    assert res.status_code == 200, res.text
    return res.json()


# Telemetry


def test_heartbeat_values_are_shown_with_their_time(client: TestClient, world: World, clock: Clock):
    res = beat(client, battery_pct=87, board_temp_c="41.5", wifi_rssi=-67, firmware_version="1.2.0")
    assert res.status_code == 204, res.text

    row = device_row(client)
    assert row["battery_pct"] == 87
    assert Decimal(row["board_temp_c"]) == Decimal("41.5")
    assert row["wifi_rssi"] == -67
    assert row["firmware_version"] == "1.2.0"
    assert datetime.fromisoformat(row["telemetry_at"]) == T0
    assert datetime.fromisoformat(row["last_seen_at"]) == T0


def test_values_not_reported_stay_empty(client: TestClient, world: World, clock: Clock):
    beat(client, battery_pct=90, board_temp_c="40.0")
    clock.advance(minutes=30)
    beat(client, battery_pct=88)  # no temperature this time

    row = device_row(client)
    assert row["battery_pct"] == 88
    assert row["board_temp_c"] is None  # not carried over from the older heartbeat
    assert datetime.fromisoformat(row["telemetry_at"]) == T0 + timedelta(minutes=30)


def test_device_that_never_reported_has_no_telemetry(client: TestClient, world: World):
    row = device_row(client)
    assert row["battery_pct"] is None
    assert row["board_temp_c"] is None
    assert row["telemetry_at"] is None
    assert row["connection_state"] == "OFFLINE"


@pytest.mark.parametrize("key", [None, "wrong-key"])
def test_unknown_key_is_refused_and_nothing_is_saved(client: TestClient, db: Session, world: World, key):
    assert beat(client, key, battery_pct=50).status_code == 401
    assert db.scalar(select(func.count()).select_from(DeviceHeartbeat)) == 0


def test_revoked_key_is_refused(client: TestClient, db: Session, world: World, clock: Clock):
    world.device.key_revoked_at = T0
    db.commit()
    assert beat(client, battery_pct=50).status_code == 401


def test_new_key_works_and_old_key_stops(client: TestClient, db: Session, world: World, clock: Clock):
    url = f"/v1/admin/devices/{world.device.device_id}"
    admin = auth_header(client, ADMIN)
    client.post(f"{url}/revoke", headers=admin, json={"reason": "Key leaked"})
    new_key = client.post(f"{url}/rekey", headers=admin, json={"reason": "Reflashed"}).json()["device_key"]
    assert beat(client, key=KEY, battery_pct=50).status_code == 401
    assert beat(client, key=new_key, battery_pct=50).status_code == 204


@pytest.mark.parametrize(
    "body", [{"battery_pct": 101}, {"board_temp_c": "200"}, {"wifi_rssi": 5}, {"board_temp_c": "41.55"}]
)
def test_impossible_values_are_rejected(client: TestClient, world: World, body: dict):
    assert beat(client, **body).status_code == 422


# Missing uploads


def add_upload(db: Session, world: World, at: datetime) -> None:
    db.add(
        MeterReading(
            submeter_id=world.device.submeter_id,
            device_id=world.device.device_id,
            source=ReadingSource.DEVICE,
            reading_kwh=Decimal("1200.000"),
            status=ReadingStatus.ACCEPTED,
            captured_at=at,
            received_at=at,
        )
    )
    db.commit()


def test_connection_states(client: TestClient, db: Session, world: World, clock: Clock):
    beat(client, battery_pct=80)
    row = device_row(client)
    assert row["connection_state"] == "MISSING_UPLOADS"  # heartbeat but no upload yet
    assert row["last_upload_at"] is None

    add_upload(db, world, T0)
    assert device_row(client)["connection_state"] == "ONLINE"

    clock.advance(minutes=90)
    beat(client, battery_pct=79)  # still alive, but no upload for 90 minutes
    row = device_row(client)
    assert row["connection_state"] == "MISSING_UPLOADS"
    assert datetime.fromisoformat(row["last_upload_at"]) == T0

    clock.advance(minutes=61)  # and now no heartbeat either
    assert device_row(client)["connection_state"] == "OFFLINE"


def test_state_rules():
    now = T0
    assert device_health.connection_state(None, None, now) == "OFFLINE"
    assert device_health.connection_state(now - timedelta(minutes=60), now, now) == "ONLINE"
    old = now - timedelta(minutes=61)
    assert device_health.connection_state(old, old, now) == "OFFLINE"
    assert device_health.connection_state(old, None, now) == "OFFLINE"
    # A recent upload counts as contact even without a heartbeat.
    assert device_health.connection_state(None, now, now) == "ONLINE"
    assert device_health.connection_state(old, now, now) == "ONLINE"
    assert device_health.connection_state(now, now - timedelta(minutes=61), now) == "MISSING_UPLOADS"


# Alerts


def test_hot_board_opens_one_thermal_alert_then_closes_it(client: TestClient, world: World, clock: Clock):
    beat(client, board_temp_c="74.0")
    [alert] = alerts(client)
    assert alert["alert_type"] == "THERMAL"
    assert alert["severity"] == "WARNING"
    assert alert["device_serial"] == "ESP-0001"
    assert alert["unit_name"] == "Room 1"
    assert alert["property_name"] == "Demo House"
    assert alert["details"] == {"board_temp_c": "74.0"}
    assert device_row(client)["open_alerts"] == 1

    clock.advance(minutes=30)
    beat(client, board_temp_c="82.5")  # hotter: the same alert becomes critical
    [alert] = alerts(client)
    assert alert["severity"] == "CRITICAL"

    clock.advance(minutes=30)
    beat(client, board_temp_c="55.0")
    assert alerts(client) == []
    [closed] = alerts(client, "resolved")
    assert datetime.fromisoformat(closed["resolved_at"]) == T0 + timedelta(minutes=60)
    assert closed["resolved_by_email"] is None  # closed by the system

    clock.advance(minutes=30)
    beat(client, board_temp_c="71.0")
    assert len(alerts(client)) == 1
    assert len(alerts(client, "all")) == 2


def test_alignment_and_tamper_alerts_keep_their_installation(
    client: TestClient, db: Session, world: World, clock: Clock
):
    device = world.device
    device_health.open_alert(db, device, AlertType.ALIGNMENT, AlertSeverity.WARNING, "Display not framed", T0)
    device_health.open_alert(db, device, AlertType.TAMPER, AlertSeverity.CRITICAL, "Image changed", T0)
    db.commit()

    # Move the device to Room 2: the old alerts still point at Room 1.
    sub2 = db.scalar(select(Submeter).where(Submeter.room_id == world.room2.room_id))
    assert sub2 is not None
    device.submeter_id = sub2.submeter_id
    db.commit()

    found = {a["alert_type"]: a for a in alerts(client)}
    assert set(found) == {"ALIGNMENT", "TAMPER"}
    assert found["TAMPER"]["severity"] == "CRITICAL"
    for alert in found.values():
        assert alert["device_id"] == str(device.device_id)
        assert alert["unit_id"] == str(world.room1.room_id)
        assert alert["property_id"] == str(world.prop.property_id)


def test_only_one_open_alert_per_type(db: Session, world: World):
    for message in ("first", "second"):
        device_health.open_alert(db, world.device, AlertType.TAMPER, AlertSeverity.CRITICAL, message, T0)
        db.commit()
    rows = db.scalars(select(DeviceAlert)).all()
    assert [a.message for a in rows] == ["second"]


def test_unpaired_device_alert_has_no_installation(client: TestClient, db: Session, world: World):
    world.device.submeter_id = None
    db.commit()
    device_health.open_alert(db, world.device, AlertType.TAMPER, AlertSeverity.CRITICAL, "x", T0)
    db.commit()
    [alert] = alerts(client)
    assert alert["unit_id"] is None
    assert alert["property_name"] is None


def test_alerts_are_admin_only(client: TestClient, world: World):
    assert client.get("/v1/admin/alerts").status_code == 401
    headers = auth_header(client, "landlord@test.local")
    assert client.get("/v1/admin/alerts", headers=headers).status_code == 403


def test_alerts_list_is_newest_first(client: TestClient, db: Session, world: World):
    device_health.open_alert(db, world.device, AlertType.TAMPER, AlertSeverity.CRITICAL, "old", T0)
    device_health.open_alert(
        db, world.device, AlertType.ALIGNMENT, AlertSeverity.WARNING, "new", T0 + timedelta(hours=1)
    )
    db.commit()
    assert [a["message"] for a in alerts(client)] == ["new", "old"]
    assert uuid.UUID(alerts(client)[0]["id"])


# Alert details


def detail(client: TestClient, alert_id: str, email: str = ADMIN):
    return client.get(f"/v1/admin/alerts/{alert_id}", headers=auth_header(client, email))


def test_detail_shows_telemetry_and_what_is_missing(client: TestClient, world: World, clock: Clock):
    beat(client, battery_pct=90, board_temp_c="45.0", wifi_rssi=-60, firmware_version="1.2.0")
    clock.advance(minutes=30)
    beat(client, battery_pct=89, board_temp_c="75.0")  # hot, and no Wi-Fi value this time
    [alert] = alerts(client)

    res = detail(client, alert["id"])
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["alert_type"] == "THERMAL"
    assert out["unit_name"] == "Room 1"
    assert [h["battery_pct"] for h in out["heartbeats"]] == [89, 90]  # newest first
    assert datetime.fromisoformat(out["heartbeats"][0]["received_at"]) == T0 + timedelta(minutes=30)
    assert out["heartbeats"][0]["wifi_rssi"] is None
    assert out["missing_values"] == ["wifi_rssi"]
    assert out["telemetry_status"] == "fresh"
    assert out["last_upload"] is None
    assert out["upload_status"] == "none"
    assert out["device"]["serial_number"] == "ESP-0001"
    assert out["device"]["connection_state"] == "MISSING_UPLOADS"


def test_detail_marks_old_data_as_stale(client: TestClient, db: Session, world: World, clock: Clock):
    beat(client, battery_pct=80, board_temp_c="72.0", wifi_rssi=-70)
    add_upload(db, world, T0)
    [alert] = alerts(client)
    clock.advance(hours=3)  # nothing received since

    out = detail(client, alert["id"]).json()
    assert out["telemetry_status"] == "stale"
    assert out["upload_status"] == "stale"
    assert out["missing_values"] == []
    assert datetime.fromisoformat(out["last_upload"]["received_at"]) == T0
    assert out["last_upload"]["status"] == "ACCEPTED"
    assert out["device"]["connection_state"] == "OFFLINE"
    # The old values are still shown as recorded, with their time; nothing is updated or guessed.
    assert Decimal(out["heartbeats"][0]["board_temp_c"]) == Decimal("72.0")


def test_detail_of_a_device_that_never_reported(client: TestClient, db: Session, world: World):
    alert = device_health.open_alert(db, world.device, AlertType.TAMPER, AlertSeverity.CRITICAL, "x", T0)
    db.commit()
    out = detail(client, str(alert.alert_id)).json()
    assert out["heartbeats"] == []
    assert out["telemetry_status"] == "none"
    assert out["missing_values"] == ["battery_pct", "board_temp_c", "wifi_rssi"]
    assert out["device"]["battery_pct"] is None


def test_detail_includes_resolved_alerts(client: TestClient, world: World, clock: Clock):
    beat(client, board_temp_c="75.0")
    clock.advance(minutes=30)
    beat(client, board_temp_c="50.0")
    [closed] = alerts(client, "resolved")
    assert detail(client, closed["id"]).json()["resolved_at"] is not None


def test_detail_unknown_and_admin_only(client: TestClient, db: Session, world: World):
    assert detail(client, str(uuid.uuid4())).status_code == 404
    alert = device_health.open_alert(db, world.device, AlertType.TAMPER, AlertSeverity.CRITICAL, "x", T0)
    db.commit()
    assert client.get(f"/v1/admin/alerts/{alert.alert_id}").status_code == 401
    assert detail(client, str(alert.alert_id), "landlord@test.local").status_code == 403


# Review fixes


def test_single_migration_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    assert len(ScriptDirectory.from_config(Config("alembic.ini")).get_heads()) == 1


def test_upload_only_device_is_online(client: TestClient, db: Session, world: World, clock: Clock):
    add_upload(db, world, T0)
    assert device_row(client)["connection_state"] == "ONLINE"


def test_time_without_timezone_is_refused(client: TestClient, world: World):
    assert beat(client, reported_at="2026-12-20T02:00:00").status_code == 422
    assert beat(client, reported_at="2026-12-20T02:00:00+08:00").status_code == 204


@pytest.mark.parametrize("key", [None, "wrong-key"])
def test_key_is_checked_before_the_body(client: TestClient, world: World, key):
    assert beat(client, key, battery_pct=500).status_code == 401
    res = client.post("/v1/device/heartbeat", headers={"X-Device-Key": "x"} if key else {}, content=b"not json")
    assert res.status_code == 401


def test_bad_body_with_a_valid_key_is_422(client: TestClient, world: World):
    res = client.post("/v1/device/heartbeat", headers={"X-Device-Key": KEY}, content=b"not json")
    assert res.status_code == 422


def test_latest_heartbeat_is_the_newest_row(client: TestClient, db: Session, world: World, clock: Clock):
    for pct in (90, 85, 80):
        beat(client, battery_pct=pct)
        clock.advance(minutes=5)
    latest = device_health.latest_heartbeats(db, [world.device.device_id])
    assert latest[world.device.device_id].battery_pct == 80
    assert device_health.latest_heartbeats(db, []) == {}


def revoke(client: TestClient, world: World):
    return client.post(
        f"/v1/admin/devices/{world.device.device_id}/revoke",
        headers=auth_header(client, ADMIN),
        json={"reason": "Key leaked"},
    )


def test_revoking_closes_the_devices_alerts(client: TestClient, world: World, clock: Clock):
    beat(client, board_temp_c="75.0")
    assert len(alerts(client)) == 1
    assert revoke(client, world).status_code == 200
    assert alerts(client) == []
    [closed] = alerts(client, "resolved")
    assert closed["resolved_by_email"] == ADMIN


def resolve(client: TestClient, alert_id: str, email: str = ADMIN, **body):
    return client.post(f"/v1/admin/alerts/{alert_id}/resolve", headers=auth_header(client, email), json=body)


def test_admin_can_resolve_an_alert(client: TestClient, db: Session, world: World, clock: Clock):
    beat(client, board_temp_c="75.0")
    [alert] = alerts(client)
    assert resolve(client, alert["id"], reason="   ").status_code == 422
    res = resolve(client, alert["id"], reason="Fan replaced")
    assert res.status_code == 200, res.text
    assert res.json()["resolved_by_email"] == ADMIN
    assert alerts(client) == []
    assert resolve(client, alert["id"], reason="again").status_code == 409
    assert resolve(client, str(uuid.uuid4()), reason="x").status_code == 404
    log = db.scalar(select(AuditLog).where(AuditLog.action == "device_alert.resolved"))
    assert log is not None and log.reason == "Fan replaced"


def test_resolving_is_admin_only(client: TestClient, world: World, clock: Clock):
    beat(client, board_temp_c="75.0")
    [alert] = alerts(client)
    assert client.post(f"/v1/admin/alerts/{alert['id']}/resolve", json={"reason": "x"}).status_code == 401
    assert resolve(client, alert["id"], "landlord@test.local", reason="x").status_code == 403


def open_types(db: Session) -> list[str]:
    rows = db.scalars(select(DeviceAlert).where(DeviceAlert.resolved_at.is_(None))).all()
    return sorted(a.alert_type.value for a in rows)


def test_connection_check_opens_and_closes_alerts(client: TestClient, db: Session, world: World, clock: Clock):
    device_health.check_connections(db, T0)
    assert open_types(db) == []  # never made contact: nothing is guessed

    beat(client, battery_pct=80)  # heartbeat, no uploads
    clock.advance(minutes=61)
    beat(client, battery_pct=79)
    device_health.check_connections(db, clock.now)
    device_health.check_connections(db, clock.now)  # running twice makes no duplicate
    assert open_types(db) == ["MISSING_UPLOADS"]

    clock.advance(minutes=61)  # now silent altogether
    device_health.check_connections(db, clock.now)
    assert open_types(db) == ["OFFLINE"]
    [offline] = alerts(client)
    assert offline["unit_name"] == "Room 1" and offline["property_name"] == "Demo House"

    add_upload(db, world, clock.now)  # back
    device_health.check_connections(db, clock.now)
    assert open_types(db) == []


def test_heartbeat_closes_offline_alert(client: TestClient, db: Session, world: World, clock: Clock):
    add_upload(db, world, T0)
    device_health.check_connections(db, T0 + timedelta(minutes=61))
    assert open_types(db) == ["OFFLINE"]
    clock.advance(minutes=62)
    beat(client, battery_pct=80)
    assert "OFFLINE" not in open_types(db)


def test_unpaired_and_revoked_devices_are_not_watched(db: Session, world: World):
    add_upload(db, world, T0)
    world.device.submeter_id = None
    db.commit()
    device_health.check_connections(db, T0 + timedelta(hours=5))
    assert open_types(db) == []
