"""Tenant data privacy (SRS US-03).

1. A tenant gets only their active tenancy's unit and readings from their tenancy dates.
2. Another tenancy, or an ended one, is refused in the query itself (404), not just hidden.
3. Payment proof: only the bill's tenant and the property's landlord get a private
   link; a System Administrator never does.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.config import settings
from app.main import app
from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillStatus,
    Forecast,
    ForecastStatus,
    MeterReading,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    TenantAssignment,
)
from tests.conftest import auth_header, make_user
from tests.test_units import make_room

# 10:00 on 5 Dec 2026 in Manila (UTC+8).
START = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF = b"%PDF-1.7\n" + b"0" * 64


def manila(y: int, m: int, d: int, hour: int = 12) -> datetime:
    return datetime(y, m, d, hour, tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock():
    c = Clock()
    app.dependency_overrides[get_now] = lambda: c.now
    yield c
    app.dependency_overrides.pop(get_now, None)


@pytest.fixture(autouse=True)
def private_uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))


@dataclass
class World:
    room_a: Room
    room_b: Room
    tenancy_a: TenantAssignment
    former_tenancy: TenantAssignment
    sent_bill: Bill
    draft_bill: Bill
    former_bill: Bill
    bill_b: Bill


def add_reading(db, room, at, kwh="1100", status=ReadingStatus.ACCEPTED) -> MeterReading:
    reading = MeterReading(
        submeter_id=room.submeter.submeter_id,
        source=ReadingSource.DEVICE,
        reading_kwh=Decimal(kwh),
        status=status,
        captured_at=at,
    )
    db.add(reading)
    db.commit()
    return reading


def add_bill(db, room, tenancy, reading, start: date, status=BillStatus.SENT) -> Bill:
    period = BillingPeriod(property_id=room.property_id, start_date=start, end_date=start + timedelta(days=29))
    db.add(period)
    db.flush()
    bill = Bill(
        assignment_id=tenancy.assignment_id,
        billing_period_id=period.billing_period_id,
        current_reading_id=reading.reading_id,
        previous_reading_kwh=Decimal("1000"),
        current_reading_kwh=reading.reading_kwh,
        total_kwh=reading.reading_kwh - Decimal("1000"),
        rate_per_kwh=Decimal("12.5"),
        electricity_charge=Decimal("1250.00"),
        total_amount=Decimal("1250.00"),
        status=status,
    )
    db.add(bill)
    db.commit()
    return bill


@pytest.fixture
def world(db: Session, clock) -> World:
    landlord_a = make_user(db, "landlord.a@test.local", Role.LANDLORD)
    landlord_b = make_user(db, "landlord.b@test.local", Role.LANDLORD)
    tenant_a = make_user(db, "tenant.a@test.local", Role.TENANT)
    tenant_b = make_user(db, "tenant.b@test.local", Role.TENANT)
    former = make_user(db, "former@test.local", Role.TENANT)
    make_user(db, "admin@test.local", Role.ADMIN)

    room_a = make_room(db, landlord_a.user_id, "A1")
    room_b = make_room(db, landlord_b.user_id, "B1")
    former_tenancy = TenantAssignment(
        tenant_id=former.user_id, room_id=room_a.room_id, start_date=date(2026, 6, 1), end_date=date(2026, 10, 31)
    )
    tenancy_a = TenantAssignment(tenant_id=tenant_a.user_id, room_id=room_a.room_id, start_date=date(2026, 11, 15))
    tenancy_b = TenantAssignment(tenant_id=tenant_b.user_id, room_id=room_b.room_id, start_date=date(2026, 11, 1))
    db.add_all([former_tenancy, tenancy_a, tenancy_b])
    db.commit()

    # Room A1 readings: the former tenant's, then tenant A's (one flagged).
    old = add_reading(db, room_a, manila(2026, 10, 20), "1050")
    add_reading(db, room_a, manila(2026, 11, 20), "1100")
    current = add_reading(db, room_a, manila(2026, 12, 4), "1150")
    add_reading(db, room_a, manila(2026, 12, 5, 9), "9999", ReadingStatus.FLAGGED)
    reading_b = add_reading(db, room_b, manila(2026, 12, 4), "1200")

    return World(
        room_a=room_a,
        room_b=room_b,
        tenancy_a=tenancy_a,
        former_tenancy=former_tenancy,
        sent_bill=add_bill(db, room_a, tenancy_a, current, date(2026, 11, 1)),
        draft_bill=add_bill(db, room_a, tenancy_a, current, date(2026, 12, 1), BillStatus.DRAFT),
        former_bill=add_bill(db, room_a, former_tenancy, old, date(2026, 10, 1)),
        bill_b=add_bill(db, room_b, tenancy_b, reading_b, date(2026, 11, 1)),
    )


def readings(client, email, room, **params):
    return client.get(f"/v1/units/{room.room_id}/readings", params=params, headers=auth_header(client, email))


def kwh_list(response) -> list[str]:
    return [r["reading_kwh"] for r in response.json()["readings"]]


# ---- 1. Only the tenancy's unit and dates ---------------------------------------------


def test_tenant_gets_only_their_tenancy_readings(client, world):
    r = readings(client, "tenant.a@test.local", world.room_a)
    assert r.status_code == 200
    body = r.json()
    assert body["from_date"] == "2026-11-15"  # last 30 days, narrowed to the tenancy start
    assert body["to_date"] == "2026-12-05"
    assert kwh_list(r) == ["1150.000", "1100.000"]  # newest first; flagged one never shown
    assert {x["status"] for x in body["readings"]} == {"ACCEPTED"}


def test_tenant_cannot_widen_the_range_to_the_previous_occupant(client, world):
    r = readings(client, "tenant.a@test.local", world.room_a, **{"from": "2026-10-01", "to": "2026-12-05"})
    assert r.json()["from_date"] == "2026-11-15"
    assert "1050.000" not in kwh_list(r)

    before = readings(client, "tenant.a@test.local", world.room_a, **{"from": "2026-10-01", "to": "2026-10-31"})
    assert before.status_code == 200 and kwh_list(before) == []


def test_landlord_and_admin_see_the_whole_history(client, world):
    for email in ("landlord.a@test.local", "admin@test.local"):
        r = readings(client, email, world.room_a, **{"from": "2026-10-01"})
        assert kwh_list(r) == ["9999.000", "1150.000", "1100.000", "1050.000"]


def test_bad_ranges_are_422(client, world):
    assert readings(client, "tenant.a@test.local", world.room_a, **{"from": "2026-12-05", "to": "2026-12-01"}).status_code == 422
    assert readings(client, "landlord.a@test.local", world.room_a, **{"from": "2025-01-01"}).status_code == 422


def test_summary_leaves_out_readings_from_before_the_tenancy(client, db, world):
    newcomer = make_user(db, "new@test.local", Role.TENANT)
    db.add(TenantAssignment(tenant_id=newcomer.user_id, room_id=world.room_b.room_id, start_date=date(2026, 12, 5)))
    db.commit()  # moved in today; room B1's last reading is from yesterday

    mine = client.get(f"/v1/units/{world.room_b.room_id}/summary", headers=auth_header(client, "new@test.local"))
    assert mine.json()["reading_status"] == "none" and mine.json()["cumulative_kwh"] is None
    landlord = client.get(
        f"/v1/units/{world.room_b.room_id}/summary", headers=auth_header(client, "landlord.b@test.local")
    )
    assert landlord.json()["cumulative_kwh"] == "1200.000"


def test_forecast_spanning_the_previous_occupant_is_hidden_from_the_tenant(client, db, world):
    db.add(
        Forecast(
            submeter_id=world.room_a.submeter.submeter_id,
            period_start=date(2026, 11, 1),  # before tenant A moved in (15 Nov)
            period_end=date(2026, 12, 31),
            status=ForecastStatus.READY,
            projected_cost_mean=Decimal("1500"),
            projected_cost_low=Decimal("1400"),
            projected_cost_high=Decimal("1600"),
        )
    )
    db.commit()
    url = f"/v1/units/{world.room_a.room_id}/summary"
    assert client.get(url, headers=auth_header(client, "tenant.a@test.local")).json()["forecast"]["status"] == "insufficient_data"
    assert client.get(url, headers=auth_header(client, "landlord.a@test.local")).json()["forecast"]["status"] == "ready"


# ---- 2. Other and ended tenancies are refused at the data boundary --------------------


@pytest.mark.parametrize(
    "email, room_attr",
    [
        ("tenant.b@test.local", "room_a"),  # another tenancy
        ("former@test.local", "room_a"),  # ended tenancy
        ("landlord.b@test.local", "room_a"),  # another landlord's property
    ],
)
def test_readings_of_other_or_ended_tenancies_are_404(client, world, email, room_attr):
    assert readings(client, email, getattr(world, room_attr)).status_code == 404


def test_tenant_sees_only_their_sent_bills(client, world):
    r = client.get("/v1/bills", headers=auth_header(client, "tenant.a@test.local"))
    assert [b["id"] for b in r.json()] == [str(world.sent_bill.bill_id)]  # not the draft, not others'


@pytest.mark.parametrize(
    "email, bill_attr",
    [
        ("tenant.a@test.local", "bill_b"),  # another tenancy
        ("tenant.a@test.local", "draft_bill"),  # not sent yet
        ("tenant.a@test.local", "former_bill"),  # the previous occupant's
        ("former@test.local", "former_bill"),  # their own, but the tenancy has ended
        ("landlord.b@test.local", "sent_bill"),  # another landlord
    ],
)
def test_bills_outside_access_are_404(client, world, email, bill_attr):
    bill = getattr(world, bill_attr)
    r = client.get(f"/v1/bills/{bill.bill_id}", headers=auth_header(client, email))
    assert r.status_code == 404
    unknown = client.get(f"/v1/bills/{uuid.uuid4()}", headers=auth_header(client, email))
    assert r.json() == unknown.json()  # can't tell "not yours" from "doesn't exist"


def test_landlord_sees_bills_of_their_properties(client, world):
    r = client.get("/v1/bills", headers=auth_header(client, "landlord.a@test.local"))
    ids = {b["id"] for b in r.json()}
    assert ids == {str(world.sent_bill.bill_id), str(world.draft_bill.bill_id), str(world.former_bill.bill_id)}


def test_admin_is_refused_bills(client, world):
    headers = auth_header(client, "admin@test.local")
    assert client.get("/v1/bills", headers=headers).status_code == 403
    assert client.get(f"/v1/bills/{world.sent_bill.bill_id}", headers=headers).status_code == 403


# ---- 3. Payment proof --------------------------------------------------------------------


def upload(client, bill, email="tenant.a@test.local", data=PNG, name="receipt.png"):
    return client.post(
        f"/v1/bills/{bill.bill_id}/payment-proofs",
        files={"file": (name, data, "image/png")},
        headers=auth_header(client, email),
    )


def link(client, proof_id, email):
    return client.post(f"/v1/payment-proofs/{proof_id}/link", headers=auth_header(client, email))


@pytest.fixture
def proof_id(client, world) -> str:
    r = upload(client, world.sent_bill)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_tenant_and_landlord_can_open_the_proof(client, world, proof_id):
    for email in ("tenant.a@test.local", "landlord.a@test.local"):
        r = link(client, proof_id, email)
        assert r.status_code == 200
        file = client.get(r.json()["url"])  # no Authorization header: the link is the key
        assert file.status_code == 200
        assert file.content == PNG
        assert file.headers["content-type"] == "image/png"
        assert file.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("email", ["tenant.b@test.local", "former@test.local", "landlord.b@test.local"])
def test_others_get_no_link(client, world, proof_id, email):
    assert link(client, proof_id, email).status_code == 404


def test_admin_never_gets_payment_proof(client, world, proof_id):
    headers = auth_header(client, "admin@test.local")
    assert client.post(f"/v1/payment-proofs/{proof_id}/link", headers=headers).status_code == 403
    assert client.get(f"/v1/bills/{world.sent_bill.bill_id}/payment-proofs", headers=headers).status_code == 403


def test_file_needs_a_valid_link(client, world, proof_id):
    url = f"/v1/payment-proofs/{proof_id}/file"
    assert client.get(url).status_code == 422  # no token
    assert client.get(url, params={"token": "not-a-token"}).status_code == 404
    # A login token is not a link.
    login_token = auth_header(client, "tenant.a@test.local")["Authorization"].split()[1]
    assert client.get(url, params={"token": login_token}).status_code == 404


def test_link_is_not_a_login_token(client, world, proof_id):
    token = link(client, proof_id, "tenant.a@test.local").json()["url"].split("token=")[1]
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_link_expires_after_5_minutes(client, world, clock, proof_id):
    url = link(client, proof_id, "tenant.a@test.local").json()["url"]
    clock.advance(minutes=4, seconds=59)
    assert client.get(url).status_code == 200
    clock.advance(seconds=1)
    assert client.get(url).status_code == 404


def test_link_works_only_for_its_own_file(client, world, proof_id):
    other = upload(client, world.sent_bill, data=PDF, name="receipt.pdf").json()["id"]
    token = link(client, proof_id, "tenant.a@test.local").json()["url"].split("token=")[1]
    assert client.get(f"/v1/payment-proofs/{other}/file", params={"token": token}).status_code == 404


def test_link_stops_working_when_the_tenancy_ends(client, db, world, proof_id):
    url = link(client, proof_id, "tenant.a@test.local").json()["url"]
    world.tenancy_a.end_date = date(2026, 12, 4)  # moved out yesterday
    db.commit()
    assert client.get(url).status_code == 404


def test_only_photos_and_pdfs_up_to_5_mb(client, world):
    assert upload(client, world.sent_bill, data=PDF, name="r.pdf").json()["content_type"] == "application/pdf"
    # The type comes from the bytes, not from the name or the header the app sends.
    assert upload(client, world.sent_bill, data=b"GIF89a" + b"0" * 20, name="r.png").status_code == 415
    assert upload(client, world.sent_bill, data=b"<html>", name="r.png").status_code == 415
    big = PNG + b"0" * (5 * 1024 * 1024)
    assert upload(client, world.sent_bill, data=big).status_code == 413


def test_who_can_upload(client, world):
    assert upload(client, world.draft_bill).status_code == 404  # tenant can't see drafts
    assert upload(client, world.bill_b).status_code == 404  # another tenancy's bill
    assert upload(client, world.sent_bill, email="landlord.a@test.local").status_code == 403
    assert upload(client, world.sent_bill, email="admin@test.local").status_code == 403


def test_paid_bill_takes_no_more_proof(client, db, world):
    world.sent_bill.status = BillStatus.PAID
    db.commit()
    assert upload(client, world.sent_bill).status_code == 409


def test_approved_proof_issues_same_downloadable_acknowledgment(client, db, world):
    proof_id = upload(client, world.sent_bill).json()["id"]
    approval = client.post(
        f"/v1/payment-proofs/{proof_id}/approve",
        json={"payment_date": "2026-12-04"},
        headers=auth_header(client, "landlord.a@test.local"),
    )
    assert approval.status_code == 200, approval.text
    details = approval.json()
    assert details["bill_id"] == str(world.sent_bill.bill_id)
    assert details["amount"] == "1250.00"
    assert details["payment_date"] == "2026-12-04"
    assert details["payer_name"] == "Test Tenant"
    assert details["payee_name"] == "Test Landlord"
    assert details["issued_at"] == START.isoformat().replace("+00:00", "Z")

    headers = auth_header(client, "tenant.a@test.local")
    first = client.get(f"/v1/bills/{world.sent_bill.bill_id}/acknowledgment", headers=headers)
    again = client.get(f"/v1/bills/{world.sent_bill.bill_id}/acknowledgment", headers=headers)
    assert first.status_code == 200
    assert first.content == again.content
    assert first.headers["content-type"] == "application/pdf"
    assert first.headers["content-disposition"].endswith(".pdf\"")
    assert first.content.startswith(b"%PDF-")
    assert first.content.rstrip().endswith(b"%%EOF")
    assert b"BILL ID" in first.content
    assert b"AMOUNT RECEIVED" in first.content
    assert b"PAYMENT DATE" in first.content
    assert b"PAYER" in first.content
    assert b"PAYEE" in first.content
    assert b"ISSUED AT" in first.content
    assert str(world.sent_bill.bill_id).encode() in first.content
    assert b"1,250.00" in first.content
    assert b"2026-12-04" in first.content
    assert b"Test Tenant" in first.content
    assert b"Test Landlord" in first.content
    assert b"December 5, 2026 at 10:00 AM PHT" in first.content
    assert b"non-BIR" in first.content

    repeated_approval = client.post(
        f"/v1/payment-proofs/{proof_id}/approve",
        json={"payment_date": "2026-12-03"},
        headers=auth_header(client, "landlord.a@test.local"),
    )
    assert repeated_approval.status_code == 200
    assert repeated_approval.json() == details
    assert world.sent_bill.status == BillStatus.PAID


def test_pending_and_rejected_proofs_have_no_acknowledgment(client, world):
    pending = upload(client, world.sent_bill).json()["id"]
    tenant_headers = auth_header(client, "tenant.a@test.local")
    ack_url = f"/v1/bills/{world.sent_bill.bill_id}/acknowledgment"
    assert client.get(ack_url, headers=tenant_headers).status_code == 404

    rejected = client.post(
        f"/v1/payment-proofs/{pending}/reject",
        headers=auth_header(client, "landlord.a@test.local"),
    )
    assert rejected.status_code == 204
    assert client.get(ack_url, headers=tenant_headers).status_code == 404
    assert client.post(
        f"/v1/payment-proofs/{pending}/approve",
        json={"payment_date": "2026-12-04"},
        headers=auth_header(client, "landlord.a@test.local"),
    ).status_code == 409


def test_only_the_owning_landlord_can_approve_and_tenant_can_download(client, world):
    proof_id = upload(client, world.sent_bill).json()["id"]
    endpoint = f"/v1/payment-proofs/{proof_id}/approve"
    body = {"payment_date": "2026-12-04"}
    assert client.post(endpoint, json=body, headers=auth_header(client, "tenant.a@test.local")).status_code == 403
    assert client.post(endpoint, json=body, headers=auth_header(client, "landlord.b@test.local")).status_code == 404
    assert client.post(endpoint, json=body, headers=auth_header(client, "admin@test.local")).status_code == 403


def test_files_are_stored_privately_under_random_names(client, world, proof_id):
    listed = client.get(
        f"/v1/bills/{world.sent_bill.bill_id}/payment-proofs", headers=auth_header(client, "tenant.a@test.local")
    ).json()
    assert [p["id"] for p in listed] == [proof_id]
    assert listed[0]["status"] == "PENDING"
    assert "storage_key" not in listed[0]  # the path on disk is never sent
    from pathlib import Path

    stored = list((Path(settings.upload_dir) / "payment_proofs").iterdir())
    assert len(stored) == 1 and "receipt" not in stored[0].name


def test_uploads_and_links_are_audited(client, db, world, proof_id):
    link(client, proof_id, "landlord.a@test.local")
    actions = db.scalars(
        select(AuditLog.action).where(AuditLog.entity_id == uuid.UUID(proof_id)).order_by(AuditLog.created_at)
    ).all()
    assert sorted(actions) == ["payment_proof.link_issued", "payment_proof.uploaded"]
