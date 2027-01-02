import hashlib
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog, Device, MeterType, Property, Role, Room, Submeter
from tests.conftest import auth_header, make_user

ADMIN = "admin@test.local"


@pytest.fixture
def rooms(db: Session) -> dict[str, Room]:
    """Room 1 and Room 2 have submeters; Room 3 does not."""
    make_user(db, ADMIN, Role.ADMIN)
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    make_user(db, "tenant@test.local", Role.TENANT)
    prop = Property(landlord_id=landlord.user_id, name="Demo House", address="Iloilo City")
    found = {name: Room(property=prop, name=name) for name in ("Room 1", "Room 2", "Room 3")}
    db.add_all([prop, *found.values()])
    for name in ("Room 1", "Room 2"):
        db.add(
            Submeter(
                room=found[name],
                meter_type=MeterType.DIGITAL_WHEEL,
                num_digits=5,
                decimal_places=1,
                max_load_kw=Decimal("3.00"),
                initial_reading_kwh=Decimal("1000.000"),
                initial_reading_date=date(2026, 12, 1),
            )
        )
    db.commit()
    return found


def post(client: TestClient, path: str, email: str = ADMIN, **body):
    return client.post(f"/v1/admin/devices{path}", headers=auth_header(client, email), json=body)


def register(client: TestClient, serial: str = "ESP-0001") -> dict:
    res = post(client, "", serial_number=serial, firmware_version="1.0.0")
    assert res.status_code == 201, res.text
    return res.json()


def test_register_returns_the_key_once_and_stores_only_its_hash(
    client: TestClient, db: Session, rooms: dict[str, Room]
):
    created = register(client)
    assert created["unit_id"] is None
    key = created["device_key"]
    assert len(key) >= 40

    device = db.get(Device, uuid.UUID(created["id"]))
    assert device is not None
    assert device.device_key_hash == hashlib.sha256(key.encode()).hexdigest()

    listed = client.get("/v1/admin/devices", headers=auth_header(client, ADMIN)).json()
    assert "device_key" not in listed[0]


def test_duplicate_serial_is_refused(client: TestClient, rooms: dict[str, Room]):
    register(client, "ESP-0001")
    assert post(client, "", serial_number=" ESP-0001 ").status_code == 409
    assert post(client, "", serial_number="   ").status_code == 422


def test_serials_are_one_case(client: TestClient, db: Session, rooms: dict[str, Room]):
    created = register(client, "esp-0001")
    assert created["serial_number"] == "ESP-0001"
    for typed in ("ESP-0001", "Esp-0001", " esp-0001 "):
        assert post(client, "", serial_number=typed).status_code == 409
    assert len(db.scalars(select(Device)).all()) == 1


def test_serial_check_ignores_case_of_older_rows(client: TestClient, db: Session, rooms: dict[str, Room]):
    db.add(Device(serial_number="esp-old", device_key_hash="b" * 64))
    db.commit()
    assert post(client, "", serial_number="ESP-OLD").status_code == 409


def test_bind_pairs_with_the_unit_and_is_audited(client: TestClient, db: Session, rooms: dict[str, Room]):
    device = register(client)
    res = post(client, f"/{device['id']}/bind", unit_id=str(rooms["Room 1"].room_id))
    assert res.status_code == 200, res.text
    assert res.json()["unit_name"] == "Room 1"
    assert res.json()["property_name"] == "Demo House"

    log = db.scalar(select(AuditLog).where(AuditLog.action == "device.bound"))
    assert log is not None
    assert log.new_value["unit_name"] == "Room 1"


def test_bind_conflicts_keep_the_original_pairing(client: TestClient, rooms: dict[str, Room]):
    first = register(client, "ESP-0001")
    second = register(client, "ESP-0002")
    room1, room2 = str(rooms["Room 1"].room_id), str(rooms["Room 2"].room_id)
    assert post(client, f"/{first['id']}/bind", unit_id=room1).status_code == 200

    # The device is already paired elsewhere.
    assert post(client, f"/{first['id']}/bind", unit_id=room2).status_code == 409
    # The unit already has another device.
    assert post(client, f"/{second['id']}/bind", unit_id=room1).status_code == 409

    devices = client.get("/v1/admin/devices", headers=auth_header(client, ADMIN)).json()
    pairing = {d["serial_number"]: d["unit_name"] for d in devices}
    assert pairing == {"ESP-0001": "Room 1", "ESP-0002": None}


def test_bind_needs_a_unit_with_a_submeter(client: TestClient, rooms: dict[str, Room]):
    device = register(client)
    assert post(client, f"/{device['id']}/bind", unit_id=str(rooms["Room 3"].room_id)).status_code == 404
    assert post(client, f"/{device['id']}/bind", unit_id=str(uuid.uuid4())).status_code == 404
    assert post(client, f"/{uuid.uuid4()}/bind", unit_id=str(rooms["Room 1"].room_id)).status_code == 404


def test_unbind_frees_the_unit(client: TestClient, rooms: dict[str, Room]):
    first = register(client, "ESP-0001")
    second = register(client, "ESP-0002")
    room1 = str(rooms["Room 1"].room_id)
    post(client, f"/{first['id']}/bind", unit_id=room1)

    assert post(client, f"/{first['id']}/unbind").status_code == 422  # reason required
    res = post(client, f"/{first['id']}/unbind", reason="Moved to Room 2")
    assert res.status_code == 200
    assert res.json()["unit_id"] is None
    assert post(client, f"/{first['id']}/unbind", reason="again").status_code == 409
    assert post(client, f"/{second['id']}/bind", unit_id=room1).status_code == 200


def test_revoke_unpairs_and_blocks_pairing(client: TestClient, db: Session, rooms: dict[str, Room]):
    device = register(client)
    room1 = str(rooms["Room 1"].room_id)
    post(client, f"/{device['id']}/bind", unit_id=room1)

    res = post(client, f"/{device['id']}/revoke", reason="Camera stolen")
    assert res.status_code == 200
    assert res.json()["key_revoked"] is True
    assert res.json()["unit_id"] is None

    assert post(client, f"/{device['id']}/revoke", reason="again").status_code == 409
    assert post(client, f"/{device['id']}/bind", unit_id=room1).status_code == 409

    log = db.scalar(select(AuditLog).where(AuditLog.action == "device.key_revoked"))
    assert log is not None
    assert log.reason == "Camera stolen"
    assert log.old_value["pairing"]["unit_name"] == "Room 1"


def test_revoked_device_gets_a_new_key_and_can_be_paired_again(
    client: TestClient, db: Session, rooms: dict[str, Room]
):
    device = register(client)
    room1 = str(rooms["Room 1"].room_id)
    post(client, f"/{device['id']}/bind", unit_id=room1)
    post(client, f"/{device['id']}/revoke", reason="Key may have leaked")

    res = post(client, f"/{device['id']}/rekey", reason="Reflashed the board")
    assert res.status_code == 200, res.text
    out = res.json()
    new_key = out["device_key"]
    assert new_key != device["device_key"]
    assert out["key_revoked"] is False
    assert out["unit_id"] is None  # pair it again after a revoke

    stored = db.get(Device, uuid.UUID(device["id"]))
    db.refresh(stored)
    assert stored.device_key_hash == hashlib.sha256(new_key.encode()).hexdigest()
    assert stored.device_key_hash != hashlib.sha256(device["device_key"].encode()).hexdigest()

    assert post(client, f"/{device['id']}/bind", unit_id=room1).status_code == 200
    listed = client.get("/v1/admin/devices", headers=auth_header(client, ADMIN)).json()
    assert "device_key" not in listed[0]

    log = db.scalar(select(AuditLog).where(AuditLog.action == "device.key_reissued"))
    assert log is not None
    assert log.reason == "Reflashed the board"
    assert log.old_value == {"key_revoked": True}


def test_active_device_key_can_be_rotated(client: TestClient, db: Session, rooms: dict[str, Room]):
    device = register(client)
    room1 = str(rooms["Room 1"].room_id)
    post(client, f"/{device['id']}/bind", unit_id=room1)
    out = post(client, f"/{device['id']}/rekey", reason="Routine rotation").json()
    assert out["device_key"] != device["device_key"]
    assert out["unit_id"] == room1  # an active device keeps its pairing


def test_rekey_needs_a_reason_and_a_known_device(client: TestClient, rooms: dict[str, Room]):
    device = register(client)
    assert post(client, f"/{device['id']}/rekey", reason="  ").status_code == 422
    assert post(client, f"/{uuid.uuid4()}/rekey", reason="x").status_code == 404


@pytest.mark.parametrize("path", ["", "/{id}/bind", "/{id}/unbind", "/{id}/revoke", "/{id}/rekey"])
def test_landlords_and_tenants_are_denied(client: TestClient, rooms: dict[str, Room], path: str):
    device = register(client)
    url = f"/v1/admin/devices{path.format(id=device['id'])}"
    body = {"serial_number": "ESP-9", "unit_id": str(rooms["Room 1"].room_id), "reason": "x"}
    assert client.post(url, json=body).status_code == 401
    for email in ("landlord@test.local", "tenant@test.local"):
        assert client.post(url, headers=auth_header(client, email), json=body).status_code == 403


def test_units_show_submeter_and_paired_device(client: TestClient, rooms: dict[str, Room]):
    device = register(client)
    post(client, f"/{device['id']}/bind", unit_id=str(rooms["Room 1"].room_id))
    res = client.get("/v1/admin/units", headers=auth_header(client, ADMIN))
    assert res.status_code == 200
    units = {u["unit_name"]: u for u in res.json()}
    assert list(units) == ["Room 1", "Room 2", "Room 3"]
    assert units["Room 1"]["device_serial"] == "ESP-0001"
    assert units["Room 2"]["has_submeter"] is True and units["Room 2"]["device_id"] is None
    assert units["Room 3"]["has_submeter"] is False
    assert units["Room 1"]["property_name"] == "Demo House"


def test_units_are_admin_only(client: TestClient, rooms: dict[str, Room]):
    assert client.get("/v1/admin/units").status_code == 401
    assert client.get("/v1/admin/units", headers=auth_header(client, "landlord@test.local")).status_code == 403
