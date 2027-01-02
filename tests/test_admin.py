import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillStatus,
    Device,
    MeterReading,
    MeterType,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
    TenantAssignment,
    User,
)
from tests.conftest import auth_header, make_user

T0 = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
ADMIN = "admin@test.local"


@dataclass
class World:
    accepted: list[MeterReading]
    flagged: MeterReading  # OCR value lower than the previous reading
    unreadable: MeterReading  # OCR read nothing
    device: Device


@pytest.fixture
def world(db: Session) -> World:
    make_user(db, ADMIN, Role.ADMIN)
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    make_user(db, "tenant@test.local", Role.TENANT)
    prop = Property(landlord_id=landlord.user_id, name="Demo House", address="Iloilo City")
    room = Room(property=prop, name="Room 3")
    submeter = Submeter(
        room=room,
        meter_type=MeterType.DIGITAL_WHEEL,
        num_digits=5,
        decimal_places=1,
        max_load_kw=Decimal("3.00"),
        initial_reading_kwh=Decimal("1000.000"),
        initial_reading_date=date(2026, 12, 1),
    )
    db.add_all([prop, room, submeter])
    db.flush()
    device = Device(submeter_id=submeter.submeter_id, serial_number="ESP-0001", device_key_hash="a" * 64)
    db.add(device)
    db.flush()

    def reading(i: int, kwh: str | None, status: ReadingStatus) -> MeterReading:
        r = MeterReading(
            submeter_id=submeter.submeter_id,
            device_id=device.device_id,
            source=ReadingSource.DEVICE,
            reading_kwh=None if kwh is None else Decimal(kwh),
            ocr_confidence=Decimal("91.50"),
            status=status,
            flag_reason="R2" if status == ReadingStatus.FLAGGED else None,
            image_path="readings/sample.jpg",
            captured_at=T0 + timedelta(minutes=30 * i),
        )
        db.add(r)
        return r

    accepted = [reading(0, "1200.000", ReadingStatus.ACCEPTED), reading(1, "1203.100", ReadingStatus.ACCEPTED)]
    flagged = reading(2, "1023.400", ReadingStatus.FLAGGED)
    unreadable = reading(3, None, ReadingStatus.FLAGGED)
    db.commit()
    return World(accepted, flagged, unreadable, device)


def review(client: TestClient, reading_id: uuid.UUID, **body):
    return client.post(f"/v1/admin/readings/{reading_id}/review", headers=auth_header(client, ADMIN), json=body)


@pytest.mark.parametrize("path", ["/v1/admin/readings", "/v1/admin/rates", "/v1/admin/audit-logs", "/v1/admin/devices"])
def test_admin_only(client: TestClient, world: World, path: str):
    assert client.get(path).status_code == 401
    for email in ("landlord@test.local", "tenant@test.local"):
        assert client.get(path, headers=auth_header(client, email)).status_code == 403


def test_flagged_list_is_oldest_first_with_previous_valid(client: TestClient, world: World):
    rows = client.get("/v1/admin/readings", headers=auth_header(client, ADMIN)).json()
    assert [r["id"] for r in rows] == [str(world.flagged.reading_id), str(world.unreadable.reading_id)]
    first = rows[0]
    assert Decimal(first["previous_valid"]["reading_kwh"]) == Decimal("1203.1")
    assert first["unit_name"] == "Room 3"
    assert first["property_name"] == "Demo House"
    assert first["device_serial"] == "ESP-0001"
    assert first["has_image"] is True


def test_status_filter(client: TestClient, world: World):
    rows = client.get("/v1/admin/readings?status=ACCEPTED", headers=auth_header(client, ADMIN)).json()
    assert len(rows) == 2


def test_detail_has_history_newest_first(client: TestClient, world: World):
    headers = auth_header(client, ADMIN)
    detail = client.get(f"/v1/admin/readings/{world.flagged.reading_id}", headers=headers).json()
    assert [h["status"] for h in detail["history"]] == ["FLAGGED", "ACCEPTED", "ACCEPTED"]
    assert client.get(f"/v1/admin/readings/{uuid.uuid4()}", headers=headers).status_code == 404


def test_reason_is_required(client: TestClient, world: World):
    assert review(client, world.flagged.reading_id, decision="APPROVE", reason="   ").status_code == 422
    assert review(client, world.flagged.reading_id, decision="APPROVE").status_code == 422


def test_correct_needs_a_valid_value(client: TestClient, world: World):
    assert review(client, world.flagged.reading_id, decision="CORRECT", reason="x").status_code == 422
    bad = review(client, world.flagged.reading_id, decision="CORRECT", reason="x", corrected_kwh="-1")
    assert bad.status_code == 422


def test_correct_accepts_and_keeps_original_in_audit_log(client: TestClient, db: Session, world: World):
    res = review(client, world.flagged.reading_id, decision="CORRECT", reason="Misread digit", corrected_kwh="1204")
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["reading"]["status"] == "ACCEPTED"
    assert Decimal(out["reading"]["reading_kwh"]) == Decimal("1204")

    log = db.get(AuditLog, uuid.UUID(out["audit_log_id"]))
    assert log is not None
    assert log.action == "reading.corrected"
    assert Decimal(log.old_value["reading_kwh"]) == Decimal("1023.4")
    assert log.old_value["status"] == "FLAGGED"
    assert log.reason == "Misread digit"


def test_approve(client: TestClient, world: World):
    res = review(client, world.flagged.reading_id, decision="APPROVE", reason="Real usage spike")
    assert res.json()["reading"]["status"] == "ACCEPTED"
    assert Decimal(res.json()["reading"]["reading_kwh"]) == Decimal("1023.4")


def test_accepting_late_reading_updates_drafts_and_logs_finalized_discrepancies(
    client: TestClient, db: Session, world: World
):
    submeter = db.get(Submeter, world.flagged.submeter_id)
    assert submeter is not None
    room = db.get(Room, submeter.room_id)
    tenant = db.scalar(select(User).where(User.email == "tenant@test.local"))
    assert room is not None and tenant is not None

    assignment = TenantAssignment(
        tenant_id=tenant.user_id,
        room_id=room.room_id,
        start_date=date(2026, 12, 1),
    )
    period = BillingPeriod(
        property_id=room.property_id,
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
    )
    db.add_all([assignment, period])
    db.flush()

    rate = Decimal("14.2537")
    old_kwh = Decimal("203.100")
    old_charge = (old_kwh * rate).quantize(Decimal("0.01"))
    bills = {
        bill_status: Bill(
            assignment_id=assignment.assignment_id,
            billing_period_id=period.billing_period_id,
            version=version,
            previous_reading_id=None,
            current_reading_id=world.accepted[1].reading_id,
            previous_reading_kwh=Decimal("1000.000"),
            current_reading_kwh=Decimal("1203.100"),
            total_kwh=old_kwh,
            rate_per_kwh=rate,
            electricity_charge=old_charge,
            total_amount=old_charge + Decimal("10.00"),
            status=bill_status,
        )
        for version, bill_status in enumerate(
            (BillStatus.DRAFT, BillStatus.SENT, BillStatus.PAID), start=1
        )
    }
    db.add_all(bills.values())
    db.commit()

    response = review(
        client,
        world.flagged.reading_id,
        decision="CORRECT",
        reason="Delayed reading confirmed",
        corrected_kwh="1205.000",
    )

    assert response.status_code == 200, response.text
    draft = bills[BillStatus.DRAFT]
    new_kwh = Decimal("205.000")
    new_charge = (new_kwh * rate).quantize(Decimal("0.01"))
    assert draft.status == BillStatus.DRAFT
    assert draft.current_reading_id == world.flagged.reading_id
    assert draft.current_reading_kwh == Decimal("1205.000")
    assert draft.total_kwh == new_kwh
    assert draft.electricity_charge == new_charge
    assert draft.total_amount == new_charge + Decimal("10.00")

    for bill_status in (BillStatus.SENT, BillStatus.PAID):
        finalized = bills[bill_status]
        assert finalized.status == bill_status
        assert finalized.current_reading_id == world.accepted[1].reading_id
        assert finalized.current_reading_kwh == Decimal("1203.100")
        assert finalized.total_kwh == old_kwh
        assert finalized.electricity_charge == old_charge
        assert finalized.total_amount == old_charge + Decimal("10.00")

    discrepancy_logs = list(
        db.scalars(
            select(AuditLog).where(AuditLog.action == "bill.usage_discrepancy")
        )
    )
    assert {log.entity_id for log in discrepancy_logs} == {
        bills[BillStatus.SENT].bill_id,
        bills[BillStatus.PAID].bill_id,
    }
    assert all(
        log.new_value["total_kwh"] == "205.000"
        and log.new_value["trigger_reading_id"] == str(world.flagged.reading_id)
        for log in discrepancy_logs
    )


def test_reviewed_reading_cannot_be_reviewed_again(client: TestClient, world: World):
    review(client, world.flagged.reading_id, decision="REJECT", reason="Blurry")
    assert review(client, world.flagged.reading_id, decision="APPROVE", reason="x").status_code == 409


def test_unreadable_reading_cannot_be_approved(client: TestClient, world: World):
    assert review(client, world.unreadable.reading_id, decision="APPROVE", reason="x").status_code == 422


def test_reject_keeps_previous_baseline(client: TestClient, world: World):
    res = review(client, world.unreadable.reading_id, decision="REJECT", reason="Lens blocked")
    out = res.json()["reading"]
    assert out["status"] == "REJECTED"
    assert out["reading_kwh"] is None
    assert Decimal(out["previous_valid"]["reading_kwh"]) == Decimal("1203.1")


def test_audit_log_lists_decisions_newest_first(client: TestClient, world: World):
    review(client, world.flagged.reading_id, decision="REJECT", reason="Blurry")
    review(client, world.unreadable.reading_id, decision="REJECT", reason="Lens blocked")
    logs = client.get("/v1/admin/audit-logs?entity_type=meter_reading", headers=auth_header(client, ADMIN)).json()
    assert len(logs) == 2
    assert {log["reason"] for log in logs} == {"Blurry", "Lens blocked"}
    assert all(log["user_email"] == ADMIN for log in logs)


def test_new_rate_ends_the_current_one(client: TestClient, world: World):
    headers = auth_header(client, ADMIN)

    def add(rate: str, start: str, **extra):
        body = {"provider": "MORE Power", "rate_per_kwh": rate, "effective_from": start, **extra}
        return client.post("/v1/admin/rates", headers=headers, json=body)

    assert add("13.5021", "2026-11-01").status_code == 201
    assert add("14.0000", "2026-11-01").status_code == 409  # must start after the current one
    assert add("14.2537", "2026-12-01", reason="December rate").status_code == 201

    rates = client.get("/v1/admin/rates", headers=headers).json()
    assert [(Decimal(r["rate_per_kwh"]), r["effective_to"]) for r in rates] == [
        (Decimal("14.2537"), None),
        (Decimal("13.5021"), "2026-11-30"),
    ]
    assert rates[0]["updated_by_email"] == ADMIN

    logs = client.get("/v1/admin/audit-logs?entity_type=utility_rate", headers=headers).json()
    assert sorted(log["reason"] or "" for log in logs) == ["", "December rate"]


def test_rate_must_be_positive(client: TestClient, world: World):
    body = {"provider": "MORE Power", "rate_per_kwh": "0", "effective_from": "2026-12-01"}
    assert client.post("/v1/admin/rates", headers=auth_header(client, ADMIN), json=body).status_code == 422


def test_devices_show_room_and_last_upload(client: TestClient, world: World):
    devices = client.get("/v1/admin/devices", headers=auth_header(client, ADMIN)).json()
    assert len(devices) == 1
    device = devices[0]
    assert device["serial_number"] == "ESP-0001"
    assert device["unit_name"] == "Room 3"
    assert device["property_name"] == "Demo House"
    assert device["key_revoked"] is False
    assert device["last_upload_at"] is not None


# Meter image

JPEG = b"\xff\xd8\xff\xe0" + b"meter" * 20


@pytest.fixture
def uploads(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "uploads"
    (folder / "readings").mkdir(parents=True)
    (folder / "readings" / "sample.jpg").write_bytes(JPEG)
    monkeypatch.setattr(settings, "upload_dir", str(folder))
    return folder


def image(client: TestClient, reading_id: uuid.UUID, email: str = ADMIN):
    return client.get(f"/v1/admin/readings/{reading_id}/image", headers=auth_header(client, email))


def test_image_is_served_privately(client: TestClient, world: World, uploads: Path):
    res = image(client, world.flagged.reading_id)
    assert res.status_code == 200
    assert res.content == JPEG
    assert res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("stored", [None, "readings/missing.jpg", "../outside.jpg", "readings/notes.txt"])
def test_image_404_when_missing_unsafe_or_not_an_image(
    client: TestClient, db: Session, world: World, uploads: Path, stored: str | None
):
    (uploads.parent / "outside.jpg").write_bytes(JPEG)
    (uploads / "readings" / "notes.txt").write_text("not an image")
    world.flagged.image_path = stored
    db.commit()
    res = image(client, world.flagged.reading_id)
    assert res.status_code == 404
    assert res.json()["detail"] == "This reading has no image"


def test_image_of_unknown_reading_is_404(client: TestClient, world: World, uploads: Path):
    assert image(client, uuid.uuid4()).status_code == 404


def test_image_is_admin_only(client: TestClient, world: World, uploads: Path):
    url = f"/v1/admin/readings/{world.flagged.reading_id}/image"
    assert client.get(url).status_code == 401
    for email in ("landlord@test.local", "tenant@test.local"):
        assert image(client, world.flagged.reading_id, email).status_code == 403


# Effects of a decision


def unit_summary(client: TestClient, world: World) -> dict:
    unit_id = client.get("/v1/admin/readings", headers=auth_header(client, ADMIN)).json()[0]["unit_id"]
    res = client.get(f"/v1/units/{unit_id}/summary", headers=auth_header(client, "landlord@test.local"))
    assert res.status_code == 200, res.text
    return res.json()


def test_approval_is_counted_in_consumption(client: TestClient, world: World):
    before = unit_summary(client, world)
    assert Decimal(before["cumulative_kwh"]) == Decimal("1203.1")
    assert before["has_pending_review"] is True

    review(client, world.flagged.reading_id, decision="CORRECT", reason="Misread digit", corrected_kwh="1204.5")
    after = unit_summary(client, world)
    assert Decimal(after["cumulative_kwh"]) == Decimal("1204.5")


def test_rejection_is_left_out_of_consumption(client: TestClient, world: World):
    review(client, world.flagged.reading_id, decision="REJECT", reason="Blurry")
    assert Decimal(unit_summary(client, world)["cumulative_kwh"]) == Decimal("1203.1")


def test_decisions_do_not_change_sent_or_paid_bills(client: TestClient, db: Session, world: World):
    tenant = db.scalar(select(User).where(User.email == "tenant@test.local"))
    submeter = db.get(Submeter, world.accepted[1].submeter_id)
    assert tenant is not None and submeter is not None
    room = db.get(Room, submeter.room_id)
    assert room is not None
    tenancy = TenantAssignment(tenant_id=tenant.user_id, room_id=room.room_id, start_date=date(2026, 12, 1))
    db.add(tenancy)
    db.flush()
    bills = []
    for start, bill_status in ((date(2026, 11, 1), BillStatus.PAID), (date(2026, 12, 1), BillStatus.SENT)):
        period = BillingPeriod(property_id=room.property_id, start_date=start, end_date=start + timedelta(days=29))
        db.add(period)
        db.flush()
        bill = Bill(
            assignment_id=tenancy.assignment_id,
            billing_period_id=period.billing_period_id,
            current_reading_id=world.accepted[1].reading_id,
            previous_reading_kwh=Decimal("1000"),
            current_reading_kwh=Decimal("1203.1"),
            total_kwh=Decimal("203.1"),
            rate_per_kwh=Decimal("12.5"),
            electricity_charge=Decimal("2538.75"),
            total_amount=Decimal("2538.75"),
            status=bill_status,
        )
        db.add(bill)
        bills.append(bill)
    db.commit()

    def snapshot() -> list[tuple]:
        db.expire_all()
        return [(b.status, b.current_reading_kwh, b.total_kwh, b.total_amount) for b in bills]

    before = snapshot()
    review(client, world.flagged.reading_id, decision="CORRECT", reason="Misread digit", corrected_kwh="1204.5")
    review(client, world.unreadable.reading_id, decision="REJECT", reason="Lens blocked")
    assert snapshot() == before
