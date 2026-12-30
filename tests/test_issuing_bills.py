"""User story: a landlord sends each room its own bill from the ESP32-CAM readings.

1. GET /v1/billing-periods/{id}/readings lists every room with a tenant and a submeter:
   the previous and current readings, the tenant's name and contact, and if it was sent.
2. POST /v1/billing-periods/{id}/bills sends one room or all at once: same rate,
   reasons and due date; each room's amount from its own readings.
3. Bills can be prepared before the cutoff: they cover the period's start to today.
4. A typed reading (camera misread / no reading) is saved as MANUAL and audit-logged.
5. Limits: at most 5 reasons of 20 characters, rate above 0, due date after the period,
   current reading not below the previous, no room billed twice, all or nothing.
6. Only the property's landlord can do this.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import MANILA, get_now
from app.main import app
from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillingPeriodStatus,
    BillOverhead,
    BillStatus,
    MeterReading,
    MeterType,
    PaymentProof,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
    TenantAssignment,
    User,
    UtilityRate,
)
from app.schemas.bills import BillRevisionIn, IssueBillsIn
from tests.conftest import auth_header, make_user

# 10:00 on 20 June 2026 in Manila: the June 16 – July 15 cycle is running.
NOW = datetime(2026, 6, 20, 2, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def frozen_clock():
    app.dependency_overrides[get_now] = lambda: NOW
    yield
    app.dependency_overrides.pop(get_now, None)


def manila(day: date, hour: int = 10) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=MANILA).astimezone(timezone.utc)


@dataclass
class World:
    landlord: User
    other_landlord: User
    tenant: User
    prop: Property
    a1: Room
    a2: Room
    closed: BillingPeriod  # May 16 – Jun 15, cutoff passed
    running: BillingPeriod  # Jun 16 – Jul 15, today is Jun 20


def _room(db: Session, prop: Property, name: str, initial: str) -> tuple[Room, Submeter]:
    room = Room(property_id=prop.property_id, name=name)
    db.add(room)
    db.flush()
    meter = Submeter(
        room_id=room.room_id,
        meter_type=MeterType.DIGITAL_WHEEL,
        num_digits=6,
        decimal_places=1,
        max_load_kw=Decimal("3.50"),
        initial_reading_kwh=Decimal(initial),
        initial_reading_date=date(2026, 5, 1),
    )
    db.add(meter)
    db.flush()
    return room, meter


def _reading(db: Session, meter: Submeter, kwh: str | None, when: datetime, state=ReadingStatus.ACCEPTED) -> None:
    db.add(
        MeterReading(
            submeter_id=meter.submeter_id,
            source=ReadingSource.DEVICE,
            reading_kwh=None if kwh is None else Decimal(kwh),
            status=state,
            captured_at=when,
        )
    )


@pytest.fixture
def world(db: Session) -> World:
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    other = make_user(db, "other@test.local", Role.LANDLORD)
    tenant = make_user(db, "tenant@test.local", Role.TENANT)
    tenant.first_name, tenant.last_name, tenant.mobile = "Juan", "Dela Cruz", "+639171234567"
    tenant2 = make_user(db, "tenant2@test.local", Role.TENANT)
    admin = make_user(db, "admin@test.local", Role.ADMIN)

    prop = Property(landlord_id=landlord.user_id, name="Casa Verde", address="Jaro", utility_provider="CENECO", cutoff_day=15)
    db.add(prop)
    db.flush()
    rate = UtilityRate(provider="CENECO", rate_per_kwh=Decimal("14.2537"), effective_from=date(2026, 1, 1), updated_by=admin.user_id)
    db.add(rate)
    db.flush()

    a1, m1 = _room(db, prop, "Room A1", "1000.0")
    a2, m2 = _room(db, prop, "Room A2", "500.0")
    _room(db, prop, "Room B1", "0")  # no tenant: never billed
    db.add_all(
        [
            TenantAssignment(tenant_id=tenant.user_id, room_id=a1.room_id, start_date=date(2026, 5, 1)),
            TenantAssignment(tenant_id=tenant2.user_id, room_id=a2.room_id, start_date=date(2026, 5, 1)),
        ]
    )
    # Both rooms have opening readings. A2 has no closing reading.
    _reading(db, m1, "1000.0", manila(date(2026, 5, 15)))
    _reading(db, m2, "500.0", manila(date(2026, 5, 15)))
    _reading(db, m1, "1100.0", manila(date(2026, 6, 15)))  # last one before the June 15 cutoff
    _reading(db, m1, "1150.5", manila(date(2026, 6, 19)))  # so far in the running cycle
    _reading(db, m1, "9999.0", manila(date(2026, 6, 20), 8), ReadingStatus.FLAGGED)  # failed validation

    closed = BillingPeriod(property_id=prop.property_id, start_date=date(2026, 5, 16), end_date=date(2026, 6, 15),
                           status=BillingPeriodStatus.AWAITING_MAIN_BILL, utility_rate_id=rate.rate_id,
                           main_bill_amount=Decimal("1425.37"), main_meter_kwh=Decimal("100"),
                           effective_rate_per_kwh=Decimal("14.2537"))
    running = BillingPeriod(property_id=prop.property_id, start_date=date(2026, 6, 16), end_date=date(2026, 7, 15),
                            utility_rate_id=rate.rate_id)
    db.add_all([closed, running])
    db.commit()
    return World(landlord, other, tenant, prop, a1, a2, closed, running)


def readings(client, world: World, period: BillingPeriod, email="landlord@test.local"):
    return client.get(f"/v1/billing-periods/{period.billing_period_id}/readings", headers=auth_header(client, email))


def send(client, period: BillingPeriod, body: dict, email="landlord@test.local"):
    return client.post(f"/v1/billing-periods/{period.billing_period_id}/bills", json=body, headers=auth_header(client, email))


def body(*bills: dict, **overrides) -> dict:
    return {
        "landlord_rate": "16",
        "provider_rate": "14.2537",
        "due_date": "2026-06-30",
        "overheads": [{"reason": "Common area lights", "amount_per_kwh": "1.00"}, {"reason": "Water pump"}],
        "bills": list(bills),
        **overrides,
    }


# ---- 1. Readings per room ----------------------------------------------------------------


def test_readings_list_each_tenanted_room_with_its_camera_reading(client, world):
    res = readings(client, world, world.closed)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["reading_date"] == "2026-06-15"  # cutoff passed
    assert data["provider"] == "CENECO" and Decimal(data["provider_rate"]) == Decimal("14.2537")
    units = {u["unit_name"]: u for u in data["units"]}
    assert set(units) == {"Room A1", "Room A2"}  # B1 has no tenant

    a1 = units["Room A1"]
    assert a1["tenant_name"] == "Juan Dela Cruz"
    assert a1["tenant_contact"] == "0917 123 4567"
    assert Decimal(a1["previous_kwh"]) == Decimal("1000.0")  # the meter's starting reading
    assert Decimal(a1["current_kwh"]) == Decimal("1100.0")  # nothing after the cutoff counts
    assert a1["bill_status"] == "NOT_SENT"

    a2 = units["Room A2"]
    assert a2["current_kwh"] is None
    assert a2["reading_error"] == "No camera reading yet this cycle."


# ---- 2. Sending: one room or all ---------------------------------------------------------


def test_sending_all_rooms_gives_each_its_own_bill(client, db, world):
    res = send(
        client,
        world.closed,
        body({"unit_id": str(world.a1.room_id)}, {"unit_id": str(world.a2.room_id), "current_kwh": "560.5"}),
    )
    assert res.status_code == 201, res.text
    totals = {r["unit_id"]: Decimal(r["total_amount"]) for r in res.json()}
    assert totals[str(world.a1.room_id)] == Decimal("1600.00")  # 100 kWh × ₱16
    assert totals[str(world.a2.room_id)] == Decimal("968.00")  # 60.5 kWh × ₱16

    bills = db.scalars(select(Bill)).all()
    assert len(bills) == 2 and all(b.status == BillStatus.SENT and b.sent_at for b in bills)
    assert db.get(BillingPeriod, world.closed.billing_period_id).status == BillingPeriodStatus.BILLED
    assert len(db.scalars(select(BillOverhead)).all()) == 4  # 2 reasons on each bill

    # The tenant sees their bill, with the provider's rate and the reasons.
    mine = client.get("/v1/bills", headers=auth_header(client, "tenant@test.local")).json()
    assert len(mine) == 1
    assert Decimal(mine[0]["total_kwh"]) == Decimal("100.0")
    assert Decimal(mine[0]["rate_per_kwh"]) == Decimal("16")
    assert Decimal(mine[0]["provider_rate_per_kwh"]) == Decimal("14.2537")
    assert [o["reason"] for o in mine[0]["overheads"]] == ["Common area lights", "Water pump"]
    assert mine[0]["period_end"] == "2026-06-15"


def test_cycle_with_issued_bill_cannot_be_edited_or_removed(client, world):
    # One of two rooms is billed, so the cycle is still open.
    assert send(client, world.running, body({"unit_id": str(world.a1.room_id)})).status_code == 201
    headers = auth_header(client, "landlord@test.local")
    period_id = str(world.running.billing_period_id)
    url = f"/v1/billing-periods/{period_id}"
    dates = {"start_date": "2026-06-16", "end_date": "2026-07-14"}
    assert client.patch(url, json=dates, headers=headers).status_code == 409
    assert client.delete(url, headers=headers).status_code == 409
    base = f"/v1/properties/{world.prop.property_id}/billing-periods"
    cycle = next(p for p in client.get(base, headers=headers).json() if p["id"] == period_id)
    assert cycle["status"] == "OPEN" and cycle["bills_total"] == 1
    assert not cycle["can_manage"]


def test_a_room_cant_be_billed_twice_in_a_cycle(client, world):
    assert send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).status_code == 201
    again = send(client, world.closed, body({"unit_id": str(world.a1.room_id)}))
    assert again.status_code == 409
    assert readings(client, world, world.closed).json()["units"][0]["bill_status"] == "SENT"


def test_all_or_nothing(client, db, world):
    # A2 has no reading and none was typed: nothing is sent, not even A1's bill.
    res = send(client, world.closed, body({"unit_id": str(world.a1.room_id)}, {"unit_id": str(world.a2.room_id)}))
    assert res.status_code == 422
    assert "Room A2" in res.json()["detail"]
    assert db.scalars(select(Bill)).all() == []


# ---- 3. Before the cutoff ----------------------------------------------------------------


def test_bills_can_be_prepared_before_the_cutoff(client, db, world):
    send(client, world.closed, body({"unit_id": str(world.a1.room_id)}))  # May–June bill first

    data = readings(client, world, world.running).json()
    assert data["reading_date"] == "2026-06-20"  # today, not the July 15 cutoff
    a1 = next(u for u in data["units"] if u["unit_name"] == "Room A1")
    assert Decimal(a1["previous_kwh"]) == Decimal("1100.0")  # continues from the last bill
    assert Decimal(a1["current_kwh"]) == Decimal("1150.5")  # the flagged 9999 is ignored

    res = send(client, world.running, body({"unit_id": str(world.a1.room_id)}, due_date="2026-06-27"))
    assert res.status_code == 201, res.text
    assert Decimal(res.json()[0]["total_amount"]) == Decimal("808.00")  # 50.5 × 16
    bill = db.get(Bill, uuid.UUID(res.json()[0]["bill_id"]))
    assert bill.period_end == date(2026, 6, 20)
    assert db.get(BillingPeriod, world.running.billing_period_id).status == BillingPeriodStatus.OPEN


def test_early_bill_due_date_must_be_after_today(client, world):
    res = send(client, world.running, body({"unit_id": str(world.a1.room_id)}, due_date="2026-06-20"))
    assert res.status_code == 422


# ---- 4. Typed readings -------------------------------------------------------------------


def test_a_typed_reading_is_saved_as_manual_and_logged(client, db, world):
    res = send(client, world.closed, body({"unit_id": str(world.a1.room_id), "current_kwh": "1105.0"}))
    assert res.status_code == 201, res.text
    manual = db.scalar(select(MeterReading).where(MeterReading.source == ReadingSource.MANUAL))
    assert manual.reading_kwh == Decimal("1105.0") and manual.status == ReadingStatus.ACCEPTED
    # It belongs to the cutoff day, not to today (the next cycle).
    assert manual.captured_at.replace(tzinfo=timezone.utc) < datetime(2026, 6, 15, 16, tzinfo=timezone.utc)
    bill = db.scalar(select(Bill))
    assert bill.current_reading_id == manual.reading_id
    log = db.scalar(select(AuditLog).where(AuditLog.action == "reading.manual"))
    assert Decimal(log.old_value["reading_kwh"]) == Decimal("1100")  # what the camera read
    assert Decimal(log.new_value["reading_kwh"]) == Decimal("1105")
    assert db.scalar(select(AuditLog).where(AuditLog.action == "bill.sent")) is not None


# ---- 5. Limits ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"landlord_rate": "0"},
        {"landlord_rate": "-1"},
        {"overheads": [{"reason": f"Reason {i}"} for i in range(6)]},
        {"overheads": [{"reason": "x" * 21}]},
        {"overheads": [{"reason": "   "}]},
        {"due_date": "2026-06-15"},
    ],
)
def test_invalid_bills_are_refused(client, db, world, overrides):
    res = send(client, world.closed, body({"unit_id": str(world.a1.room_id)}, **overrides))
    assert res.status_code == 422
    assert db.scalars(select(Bill)).all() == []


def test_current_reading_cant_be_below_the_previous(client, world):
    res = send(client, world.closed, body({"unit_id": str(world.a1.room_id), "current_kwh": "900"}))
    assert res.status_code == 422


def test_a_room_without_a_tenant_cant_be_billed(client, db, world):
    b1 = db.scalar(select(Room).where(Room.name == "Room B1"))
    assert send(client, world.closed, body({"unit_id": str(b1.room_id), "current_kwh": "10"})).status_code == 404


# ---- 6. Who may do this ------------------------------------------------------------------


def test_another_landlord_gets_404(client, world):
    assert readings(client, world, world.closed, "other@test.local").status_code == 404
    assert send(client, world.closed, body({"unit_id": str(world.a1.room_id)}), "other@test.local").status_code == 404


@pytest.mark.parametrize("email", ["tenant@test.local", "admin@test.local"])
def test_tenants_and_admins_are_refused(client, world, email):
    assert readings(client, world, world.closed, email).status_code == 403
    assert send(client, world.closed, body({"unit_id": str(world.a1.room_id)}), email).status_code == 403


def test_draft_is_replaced_not_overwritten(client, db, world):
    draft = Bill(
        assignment_id=db.scalar(select(TenantAssignment.assignment_id).where(TenantAssignment.room_id == world.a1.room_id)),
        billing_period_id=world.closed.billing_period_id,
        current_reading_id=db.scalar(select(MeterReading.reading_id).where(MeterReading.reading_kwh == Decimal("1100.0"))),
        previous_reading_kwh=Decimal("1000"), current_reading_kwh=Decimal("1100"), total_kwh=Decimal("100"),
        rate_per_kwh=Decimal("14"), electricity_charge=Decimal("1400"), total_amount=Decimal("1400"),
    )
    db.add(draft)
    db.commit()
    res = send(client, world.closed, body({"unit_id": str(world.a1.room_id)}))
    assert res.status_code == 201, res.text
    new = db.get(Bill, uuid.UUID(res.json()[0]["bill_id"]))
    assert new.version == 2 and new.revises_bill_id == draft.bill_id
    assert db.get(Bill, draft.bill_id).status == BillStatus.SUPERSEDED
    assert client.get(f"/v1/bills/{draft.bill_id}/export", headers=auth_header(client, "landlord@test.local")).status_code == 409


# ---- Finalized bill export ---------------------------------------------------------------


def test_landlord_exports_selected_finalized_bill_as_pdf(client, db, world, monkeypatch, tmp_path):
    from PIL import Image
    from app.core.config import settings

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    for value in ("1000", "1100"):
        reading = db.scalar(select(MeterReading).where(MeterReading.reading_kwh == Decimal(value)))
        reading.image_path = f"{value}.png"
        Image.new("RGB", (8, 8), (int(value) // 10, 0, 0)).save(tmp_path / reading.image_path)
    db.commit()
    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    response = client.get(
        f"/v1/bills/{issued['bill_id']}/export",
        headers=auth_header(client, "landlord@test.local"),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert f"{issued['bill_id']}-v1.pdf" in response.headers["content-disposition"]
    assert response.content.startswith(b"%PDF")

    from pypdf import PdfReader
    from io import BytesIO

    pages = PdfReader(BytesIO(response.content)).pages
    assert sum(len(page.images) for page in pages) >= 2
    text = "\n".join(page.extract_text() or "" for page in pages)
    for expected in (
        "Version 1",
        "Previous reading",
        "1,000.000 kWh",
        "Current reading",
        "1,100.000 kWh",
        "Consumption",
        "100.000 kWh",
        "PHP 16.00 / kWh",
        "Common area lights",
        "Water pump",
        "TOTAL",
        "PHP 1,600.00",
        "Meter-photo evidence",
    ):
        assert expected in text


def test_export_keeps_the_requested_saved_version(client, db, world):
    first = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]["bill_id"]
    headers = auth_header(client, "landlord@test.local")
    second = client.post(f"/v1/bills/{first}/revisions", json=_revision_body(), headers=headers).json()["id"]
    old_export = client.get(f"/v1/bills/{first}/export", headers=headers)
    new_export = client.get(f"/v1/bills/{second}/export", headers=headers)
    assert old_export.status_code == new_export.status_code == 200
    assert f"{first}-v1.pdf" in old_export.headers["content-disposition"]
    assert f"{second}-v2.pdf" in new_export.headers["content-disposition"]
    assert old_export.content != new_export.content


def test_denied_bill_export_returns_no_file(client, world, monkeypatch):
    from app.services.landlord_billing import bill_export

    monkeypatch.setattr(bill_export, "render_bill_pdf", lambda *_: pytest.fail("Unauthorized PDF generation"))
    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    response = client.get(
        f"/v1/bills/{issued['bill_id']}/export",
        headers=auth_header(client, "other@test.local"),
    )
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert not response.content.startswith(b"%PDF")


# ---- Immutable revisions and payment-evidence decisions --------------------------------


def _revision_body(**overrides):
    return {
        "current_reading_kwh": "1110.0",
        "rate_per_kwh": "17.0",
        "provider_rate_per_kwh": "14.2537",
        "due_date": "2026-06-30",
        "overheads": [{"reason": "Common area lights", "amount_per_kwh": "1.00"}],
        "reason": "Approved delayed camera reading",
        **overrides,
    }


@pytest.mark.parametrize("rate", ["0.01", "9.5", "12.34", "99.99"])
def test_landlord_rate_on_issue_and_revision(rate):
    issued = IssueBillsIn(**body({"unit_id": str(uuid.uuid4())}, landlord_rate=rate))
    revised = BillRevisionIn(**_revision_body(rate_per_kwh=rate))
    assert issued.landlord_rate == revised.rate_per_kwh == Decimal(rate)
    assert issued.provider_rate == revised.provider_rate_per_kwh == Decimal("14.2537")


@pytest.mark.parametrize("rate", ["0", "-1", "100", "123.45", "12.345", "0.001"])
def test_invalid_landlord_rate_on_issue_and_revision(rate):
    with pytest.raises(ValidationError):
        IssueBillsIn(**body({"unit_id": str(uuid.uuid4())}, landlord_rate=rate))
    with pytest.raises(ValidationError):
        BillRevisionIn(**_revision_body(rate_per_kwh=rate))


def test_revision_reason_respects_audit_column_length(client, db, world):
    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    url = f"/v1/bills/{issued['bill_id']}/revisions"
    owner = auth_header(client, "landlord@test.local")
    assert client.post(url, json=_revision_body(reason="x" * 256), headers=owner).status_code == 422
    assert db.query(Bill).count() == 1
    assert client.post(url, json=_revision_body(reason="x" * 255), headers=owner).status_code == 201
    assert db.scalar(select(AuditLog.reason).where(AuditLog.action == "bill.revised")) == "x" * 255


def test_revision_keeps_later_readings_and_carries_corrected_opening(client, db, world):
    from app.services.landlord_billing import bill_issuing

    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    original = db.get(Bill, uuid.UUID(issued["bill_id"]))
    count = db.query(MeterReading).count()
    response = client.post(f"/v1/bills/{original.bill_id}/revisions", json=_revision_body(),
                           headers=auth_header(client, "landlord@test.local"))
    assert response.status_code == 201
    revised = db.get(Bill, uuid.UUID(response.json()["id"]))
    assert revised.current_reading_id == original.current_reading_id
    assert db.query(MeterReading).count() == count
    assert Decimal(readings(client, world, world.closed).json()["units"][0]["current_kwh"]) == 1110
    room = readings(client, world, world.running).json()["units"][0]
    assert Decimal(room["previous_kwh"]) == 1110
    assert Decimal(room["current_kwh"]) == Decimal("1150.5")
    assert room["reading_error"] is None
    _reading(db, world.a1.submeter, "1200", manila(world.running.end_date))
    db.flush()
    bill_issuing.prepare_drafts(db, world.prop, world.running, manila(date(2026, 7, 16)))
    draft = db.scalar(select(Bill).where(Bill.status == BillStatus.DRAFT))
    assert draft.previous_reading_kwh == 1110 and draft.total_kwh == 90


def test_cutoff_decreasing_reading_is_held_and_can_recover(client, db, world, monkeypatch):
    from app.core import email

    alerts = []
    monkeypatch.setattr(email, "send_email", lambda to, *args: alerts.append(to))
    _reading(db, world.a1.submeter, "900", manila(world.closed.end_date, 20))
    db.commit()
    url = f"/v1/billing-periods/{world.closed.billing_period_id}/drafts"
    owner = auth_header(client, "landlord@test.local")
    response = client.post(url, headers=owner)
    assert response.status_code == 200
    room = response.json()["units"][0]
    assert room["bill_status"] == "PENDING_READING" and "lower" in room["reading_error"]
    bill = db.scalar(select(Bill).where(Bill.assignment_id == uuid.UUID(room["assignment_id"])))
    assert bill.previous_reading_id and bill.current_reading_id is None
    assert bill.total_kwh is None and bill.total_amount is None
    assert world.tenant.email in alerts
    _reading(db, world.a1.submeter, "1120", manila(world.closed.end_date, 22))
    db.commit()
    assert client.post(url, headers=owner).status_code == 200
    assert bill.status == BillStatus.DRAFT and bill.total_kwh == 120


def test_correction_creates_distinct_revised_version_and_audit_trail(client, db, world):
    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    original_id = uuid.UUID(issued["bill_id"])
    original_before = db.get(Bill, original_id)
    snapshot = (original_before.status, original_before.total_amount, original_before.current_reading_kwh)

    response = client.post(
        f"/v1/bills/{original_id}/revisions",
        json=_revision_body(),
        headers=auth_header(client, "landlord@test.local"),
    )
    assert response.status_code == 201, response.text
    revised = response.json()
    assert revised["id"] != str(original_id)
    assert revised["version"] == 2 and revised["status"] == "REVISED"
    assert revised["revises_bill_id"] == str(original_id)

    db.expire_all()
    original_after = db.get(Bill, original_id)
    assert (original_after.status, original_after.total_amount, original_after.current_reading_kwh) == snapshot
    log = db.scalar(select(AuditLog).where(AuditLog.action == "bill.revised"))
    assert log is not None
    assert log.entity_id == uuid.UUID(revised["id"])
    assert log.old_value["bill_id"] == str(original_id)
    assert log.reason == "Approved delayed camera reading"


@pytest.mark.parametrize("original_status", [BillStatus.SENT, BillStatus.PAID])
def test_delayed_input_never_overwrites_sent_or_paid_version(client, db, world, original_status):
    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    original = db.get(Bill, uuid.UUID(issued["bill_id"]))
    original.status = original_status
    db.commit()
    original_snapshot = (original.bill_id, original.status, original.total_amount, original.current_reading_id)

    response = client.post(
        f"/v1/bills/{original.bill_id}/revisions",
        json=_revision_body(current_reading_kwh="1120.0"),
        headers=auth_header(client, "landlord@test.local"),
    )
    assert response.status_code == 201
    db.expire_all()
    unchanged = db.get(Bill, original.bill_id)
    assert (unchanged.bill_id, unchanged.status, unchanged.total_amount, unchanged.current_reading_id) == original_snapshot


def _submit_proof(client, bill_id):
    response = client.post(
        f"/v1/bills/{bill_id}/payment-proofs",
        files={"file": ("payment.png", b"\x89PNG\r\n\x1a\nproof", "image/png")},
        headers=auth_header(client, "tenant@test.local"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_landlord_approves_submitted_evidence_and_bill_becomes_paid(client, db, world):
    bill_id = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]["bill_id"]
    proof_id = _submit_proof(client, bill_id)
    response = client.post(
        f"/v1/payment-proofs/{proof_id}/decision",
        json={"decision": "APPROVE"},
        headers=auth_header(client, "landlord@test.local"),
    )
    assert response.status_code == 200 and response.json()["status"] == "PAID"
    proof = db.get(PaymentProof, uuid.UUID(proof_id))
    assert proof.review_status == "APPROVED" and proof.reviewed_by == world.landlord.user_id
    assert db.scalar(select(AuditLog).where(AuditLog.action == "payment_proof.approved")) is not None


def test_reject_requires_note_and_keeps_resulting_sent_status(client, db, world):
    bill_id = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]["bill_id"]
    proof_id = _submit_proof(client, bill_id)
    headers = auth_header(client, "landlord@test.local")
    missing = client.post(f"/v1/payment-proofs/{proof_id}/decision", json={"decision": "REJECT"}, headers=headers)
    assert missing.status_code == 422
    assert db.get(PaymentProof, uuid.UUID(proof_id)).review_status == "SUBMITTED"

    response = client.post(
        f"/v1/payment-proofs/{proof_id}/decision",
        json={"decision": "REJECT", "note": "Reference number is unreadable"},
        headers=headers,
    )
    assert response.status_code == 200 and response.json()["status"] == "SENT"
    proof = db.get(PaymentProof, uuid.UUID(proof_id))
    assert proof.review_status == "REJECTED" and proof.rejection_note == "Reference number is unreadable"


def test_denied_proof_decision_is_not_saved(client, db, world):
    bill_id = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]["bill_id"]
    proof_id = _submit_proof(client, bill_id)
    response = client.post(
        f"/v1/payment-proofs/{proof_id}/decision",
        json={"decision": "APPROVE"},
        headers=auth_header(client, "other@test.local"),
    )
    assert response.status_code == 404
    db.expire_all()
    assert db.get(PaymentProof, uuid.UUID(proof_id)).review_status == "SUBMITTED"
    assert db.get(Bill, uuid.UUID(bill_id)).status == BillStatus.SENT


def test_revised_bill_payment_and_private_acknowledgment(client, db, world, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    old = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]["bill_id"]
    pending = _submit_proof(client, old)
    owner = auth_header(client, "landlord@test.local")
    tenant = auth_header(client, "tenant@test.local")
    revised = client.post(f"/v1/bills/{old}/revisions", json=_revision_body(), headers=owner).json()
    current = revised["id"]
    units = readings(client, world, world.closed).json()["units"]
    assert next(u for u in units if u["unit_id"] == str(world.a1.room_id))["bill_id"] == current
    assert client.post(f"/v1/payment-proofs/{pending}/decision", json={"decision": "APPROVE"}, headers=owner).status_code == 409
    receipt = f"/v1/bills/{current}/receipt"
    assert client.get(receipt, headers=tenant).status_code == 404
    proof = _submit_proof(client, current)
    decision = f"/v1/payment-proofs/{proof}/decision"
    assert client.post(decision, json={"decision": "APPROVE"}, headers=owner).json()["status"] == "PAID"
    assert client.post(decision, json={"decision": "APPROVE"}, headers=owner).status_code == 409
    saved = client.get(receipt, headers=tenant).json()
    assert saved["bill_id"] == current and saved["amount"] == revised["total_amount"]
    assert saved["payment_date"] == "2026-06-20" and saved["payer_name"] == "Juan Dela Cruz"
    assert client.get(receipt, headers=owner).json() == saved
    assert client.get(receipt, headers=auth_header(client, "tenant2@test.local")).status_code == 404
    assert client.get(receipt, headers=auth_header(client, "admin@test.local")).status_code == 403
    cycles = client.get(f"/v1/properties/{world.prop.property_id}/billing-periods", headers=owner).json()
    cycle = next(c for c in cycles if c["id"] == str(world.closed.billing_period_id))
    assert cycle["bills_total"] == cycle["bills_paid"] == 1


def test_overdue_offset_rejection_and_paid_immunity(client, db, world, monkeypatch, tmp_path):
    from app.core.config import settings
    from app.services.landlord_billing import overdue

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "billing_overdue_offset_days", None)
    issued = send(client, world.closed, body({"unit_id": str(world.a1.room_id)}, due_date="2026-06-17")).json()[0]
    bill = db.get(Bill, uuid.UUID(issued["bill_id"]))
    overdue.transition(db, date(2026, 6, 20))
    assert bill.status == BillStatus.SENT
    monkeypatch.setattr(settings, "billing_overdue_offset_days", 2)
    overdue.transition(db, date(2026, 6, 19))
    assert bill.status == BillStatus.SENT
    proof = _submit_proof(client, issued["bill_id"])
    owner = auth_header(client, "landlord@test.local")
    result = client.post(f"/v1/payment-proofs/{proof}/decision",
                         json={"decision": "REJECT", "note": "Unreadable"}, headers=owner)
    assert result.json()["status"] == "OVERDUE"
    proof = _submit_proof(client, issued["bill_id"])
    assert client.post(f"/v1/payment-proofs/{proof}/decision",
                       json={"decision": "APPROVE"}, headers=owner).json()["status"] == "PAID"
    overdue.transition(db, date(2026, 7, 1))
    db.expire_all()
    assert bill.status == BillStatus.PAID


def test_overdue_skips_old_sent_versions(client, db, world, monkeypatch):
    from app.core.config import settings

    owner = auth_header(client, "landlord@test.local")
    for room in (world.a1, world.a2):
        res = send(client, world.closed, body({"unit_id": str(room.room_id), "current_kwh": "1100"},
                                           due_date="2026-06-19"))
        assert res.status_code == 201
    old = res.json()[0]["bill_id"]
    assert client.post(f"/v1/bills/{old}/revisions", json=_revision_body(), headers=owner).status_code == 201
    monkeypatch.setattr(settings, "billing_overdue_offset_days", 0)
    rows = client.get("/v1/bills", headers=owner).json()
    assert next(b for b in rows if b["id"] == old)["status"] == "SENT"
    assert sorted(b["status"] for b in rows) == ["OVERDUE", "REVISED", "SENT"]


def test_cutoff_holds_alerts_and_recovers_without_replacing_saved_readings(client, db, world, monkeypatch):
    from app.core import email

    alerts = []
    monkeypatch.setattr(email, "send_email", lambda to, *args: alerts.append(to))
    period = world.closed
    period.status = BillingPeriodStatus.OPEN
    period.main_bill_amount = period.main_meter_kwh = period.effective_rate_per_kwh = None
    db.commit()
    url = f"/v1/billing-periods/{period.billing_period_id}"
    owner = auth_header(client, "landlord@test.local")
    assert client.post(url + "/close", headers=owner).status_code == 200
    draft = db.scalar(select(Bill).where(Bill.status == BillStatus.DRAFT))
    pending = db.scalar(select(Bill).where(Bill.status == BillStatus.PENDING_READING))
    assert draft.total_kwh == 100 and draft.total_amount == Decimal("1425.37")
    assert draft.previous_reading_id and draft.current_reading_id
    assert pending.total_kwh is None and pending.total_amount is None
    assert pending.previous_reading_kwh == 500 and pending.current_reading_id is None
    assert sorted(alerts) == ["landlord@test.local", "tenant2@test.local"]
    assert client.get("/v1/bills", headers=auth_header(client, "tenant2@test.local")).json() == []
    assert send(client, period, body({"unit_id": str(world.a1.room_id)})).status_code == 409
    assert client.post(url + "/drafts", headers=owner).status_code == 200
    assert len(alerts) == 2
    original = draft.current_reading_id
    _reading(db, world.a1.submeter, "1199", manila(date(2026, 6, 16), 1))
    _reading(db, world.a2.submeter, "570", manila(date(2026, 6, 16), 2))
    db.commit()
    result = client.put(url + "/main-bill", headers=owner,
                        json={"main_bill_amount": "1200", "main_meter_kwh": "100"})
    assert result.status_code == 200, result.text
    assert pending.status == BillStatus.DRAFT and pending.total_kwh == 70
    assert draft.current_reading_id == original and draft.total_amount == 1200
    assert send(client, period, body({"unit_id": str(world.a1.room_id), "current_kwh": "1199"})).status_code == 409
    assert send(client, period, body({"unit_id": str(world.a1.room_id)})).status_code == 201
    assert client.post(url + "/drafts", headers=owner).status_code == 200
    assert len(db.scalars(select(Bill)).all()) == 3
    assert db.scalar(select(Bill).where(Bill.status == BillStatus.SENT)).current_reading_id == original


def test_tenancy_boundaries_and_late_capture(client, db, world, monkeypatch):
    from app.core import email

    monkeypatch.setattr(email, "send_email", lambda *args: None)
    assignment = db.scalar(select(TenantAssignment).where(TenantAssignment.room_id == world.a1.room_id))
    assignment.start_date, assignment.end_date = date(2026, 5, 20), date(2026, 6, 4)
    _reading(db, world.a1.submeter, "1012", manila(assignment.start_date))
    _reading(db, world.a1.submeter, "1079", manila(date(2026, 6, 5)))
    db.commit()
    headers = auth_header(client, "landlord@test.local")
    url = f"/v1/billing-periods/{world.closed.billing_period_id}/drafts"
    assert client.post(url, headers=headers).status_code == 200
    bill = db.scalar(select(Bill).where(Bill.assignment_id == assignment.assignment_id))
    assert bill.status == BillStatus.PENDING_READING and bill.total_kwh is None
    _reading(db, world.a1.submeter, "1060", manila(assignment.end_date))
    db.commit()
    assert client.post(url, headers=headers).status_code == 200
    assert bill.status == BillStatus.DRAFT and bill.total_kwh == 48
    assert bill.period_end == assignment.end_date
    assert send(client, world.closed, body({"unit_id": str(world.a1.room_id), "previous_kwh": "1000"})).status_code == 409
    saved = send(client, world.closed, body({"unit_id": str(world.a1.room_id)})).json()[0]
    details = client.get("/v1/bills/" + saved["bill_id"], headers=headers).json()
    assert details["period_start"] == "2026-05-20" and details["period_end"] == "2026-06-04"
    assert Decimal(details["total_kwh"]) == 48
    assert client.get("/v1/bills/" + saved["bill_id"], headers=auth_header(client, "tenant@test.local")).status_code == 404


def test_cutoff_nearest_accepted_within_inclusive_window(client, db, world):
    from datetime import timedelta

    edge = manila(date(2026, 6, 17), 0)
    _reading(db, world.a2.submeter, "999", edge + timedelta(seconds=1))
    _reading(db, world.a2.submeter, "888", manila(date(2026, 6, 16)), ReadingStatus.FLAGGED)
    db.commit()
    assert readings(client, world, world.closed).json()["units"][1]["current_kwh"] is None
    _reading(db, world.a2.submeter, "535", edge)
    db.commit()
    assert Decimal(readings(client, world, world.closed).json()["units"][1]["current_kwh"]) == 535


def test_two_tenancies_in_cycle_require_distinct_assignments(client, db, world, monkeypatch):
    from app.core import email

    monkeypatch.setattr(email, "send_email", lambda *args: None)
    first = db.scalar(select(TenantAssignment).where(TenantAssignment.room_id == world.a1.room_id))
    first.end_date = date(2026, 5, 30)
    second = TenantAssignment(room_id=first.room_id, tenant_id=make_user(db, "next@test.local", Role.TENANT).user_id,
                              start_date=date(2026, 6, 2))
    db.add(second)
    _reading(db, world.a1.submeter, "1020", manila(first.end_date))
    _reading(db, world.a1.submeter, "1030", manila(date(2026, 6, 1)))
    db.commit()
    owner = auth_header(client, "landlord@test.local")
    url = f"/v1/billing-periods/{world.closed.billing_period_id}/drafts"
    assert client.post(url, headers=owner).status_code == 200
    pending = db.scalar(select(Bill).where(Bill.assignment_id == second.assignment_id))
    assert pending.status == BillStatus.PENDING_READING and pending.previous_reading_kwh is None
    assert pending.current_reading_kwh == 1100 and pending.total_kwh is None
    _reading(db, world.a1.submeter, "1040", manila(second.start_date))
    db.commit()
    assert client.post(url, headers=owner).status_code == 200
    unit = str(first.room_id)
    rows = readings(client, world, world.closed).json()["units"]
    dates = {r["assignment_id"]: (r["period_start"], r["period_end"]) for r in rows if r["unit_id"] == unit}
    assert dates == {str(first.assignment_id): ("2026-05-16", "2026-05-30"),
                     str(second.assignment_id): ("2026-06-02", "2026-06-15")}
    assert send(client, world.closed, body({"unit_id": unit, "assignment_id": str(uuid.uuid4())})).status_code == 404
    assert send(client, world.closed, body({"unit_id": unit})).status_code == 409
    result = send(client, world.closed, body(*[
        {"unit_id": unit, "assignment_id": str(a.assignment_id)} for a in (first, second)
    ]))
    assert result.status_code == 201, result.text
    assert [Decimal(row["total_amount"]) for row in result.json()] == [320, 960]


def test_handoff_excludes_earlier_occupant_from_running_cycle(client, db, world):
    first = db.scalar(select(TenantAssignment).where(TenantAssignment.room_id == world.a1.room_id))
    first.end_date = date(2026, 6, 20)
    first.revoked_at = manila(first.end_date, 9)
    next_tenant = make_user(db, "replacement@test.local", Role.TENANT)
    second = TenantAssignment(room_id=first.room_id, tenant_id=next_tenant.user_id,
                              start_date=first.end_date, created_at=NOW)
    db.add(second)
    _reading(db, world.a1.submeter, "1151", manila(first.end_date, 7))
    db.commit()
    rows = readings(client, world, world.running).json()["units"]
    new = next(row for row in rows if row["assignment_id"] == str(second.assignment_id))
    assert new["previous_kwh"] is None and new["current_kwh"] is None
