"""Tenant sign-up from a room's QR sticker, email verification and landlord approval."""

import re
from datetime import datetime, timedelta, timezone

import pytest

from app.core import email as mailer
from app.core.clock import get_now
from app.main import app
from app.models import JoinRequest, JoinRequestStatus, Property, Role, Room, TenantAssignment
from app.services.joining import set_join_code
from tests.conftest import auth_header, make_user

START = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)  # 10:00 Manila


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


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


def last_code(outbox) -> str:
    return re.search(r"\b(\d{6})\b", outbox[-1][2]).group(1)


def make_room(db, landlord, name="Room 204", prop_name="Casa Verde Residences") -> tuple[Room, str]:
    prop = Property(landlord_id=landlord.user_id, name=prop_name, address="Jaro, Iloilo City")
    room = Room(property=prop, name=name)
    db.add_all([prop, room])
    db.flush()
    code = set_join_code(room, START).code  # formatted, e.g. ABCD-2345
    db.commit()
    return room, code


def register(client, code, email="juan@test.local", **overrides):
    body = {
        "join_code": code,
        "first_name": "Juan",
        "last_name": "Dela Cruz",
        "email": email,
        "password": "long-enough-pw",
        "accepted_terms": True,
        **overrides,
    }
    return client.post("/v1/auth/register-tenant", json=body)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def landlord(db):
    return make_user(db, "landlord@test.local", Role.LANDLORD)


# ---- The sticker ------------------------------------------------------------------------


def test_check_code_accepts_typed_variants(client, db, landlord):
    _, code = make_room(db, landlord)
    for typed in (code, code.replace("-", ""), f"  {code.lower()} ", code.replace("-", " ")):
        res = client.post("/v1/join-codes/check", json={"code": typed})
        assert res.status_code == 200, typed
        assert res.json() == {"room_name": "Room 204", "property_name": "Casa Verde Residences"}


@pytest.mark.parametrize("bad", ["ZZZZ-ZZZZ", "not a code!", "ABCD-0000"])
def test_check_code_rejects_unknown_or_malformed(client, db, landlord, bad):
    make_room(db, landlord)
    res = client.post("/v1/join-codes/check", json={"code": bad})
    assert res.status_code in (404, 422)


def test_landlord_makes_code_and_replacing_it_kills_the_old_sticker(client, db, landlord, clock):
    room, old = make_room(db, landlord)
    res = client.post(f"/v1/rooms/{room.room_id}/join-code", headers=auth_header(client, "landlord@test.local"))
    assert res.status_code == 200
    new = res.json()
    assert new["qr_payload"] == f"eleconsulit://join?code={new['code'].replace('-', '')}"
    assert client.post("/v1/join-codes/check", json={"code": old}).status_code == 404
    assert client.post("/v1/join-codes/check", json={"code": new["code"]}).status_code == 200


def test_only_the_rooms_landlord_can_make_its_code(client, db, landlord, clock):
    room, _ = make_room(db, landlord)
    make_user(db, "other@test.local", Role.LANDLORD)
    make_user(db, "t@test.local", Role.TENANT)
    url = f"/v1/rooms/{room.room_id}/join-code"
    assert client.post(url, headers=auth_header(client, "other@test.local")).status_code == 404
    assert client.post(url, headers=auth_header(client, "t@test.local")).status_code == 403


# ---- Sign-up, verification, approval: the whole path ------------------------------------


def test_full_tenant_flow(client, db, landlord, clock, outbox):
    room, code = make_room(db, landlord)

    res = register(client, code)
    assert res.status_code == 201
    tenant = bearer(res.json()["access_token"])
    assert outbox[-1][0] == "juan@test.local"

    me = client.get("/v1/me", headers=tenant).json()
    assert me["role"] == "TENANT" and me["email_verified"] is False
    # Unverified: no data, not even their own request list.
    assert client.get("/v1/units", headers=tenant).status_code == 403
    assert client.get("/v1/join-requests/mine", headers=tenant).status_code == 403

    assert client.post("/v1/auth/verify-email", json={"code": last_code(outbox)}, headers=tenant).status_code == 204
    assert client.get("/v1/me", headers=tenant).json()["email_verified"] is True

    # Verified but not approved yet: still no room.
    assert client.get("/v1/units", headers=tenant).json() == []
    mine = client.get("/v1/join-requests/mine", headers=tenant).json()
    assert [r["status"] for r in mine] == ["PENDING"]

    landlord_h = auth_header(client, "landlord@test.local")
    pending = client.get("/v1/join-requests", headers=landlord_h).json()
    assert len(pending) == 1
    assert pending[0]["tenant_name"] == "Juan Dela Cruz"
    assert pending[0]["room_name"] == "Room 204"

    res = client.post(f"/v1/join-requests/{pending[0]['id']}/approve", headers=landlord_h)
    assert res.status_code == 200 and res.json()["status"] == "APPROVED"
    assert outbox[-1][1] == "You're connected to your room"

    units = client.get("/v1/units", headers=tenant).json()
    assert [u["id"] for u in units] == [str(room.room_id)]
    assert client.get("/v1/join-requests", headers=landlord_h).json() == []


def test_register_needs_terms_valid_code_and_new_email(client, db, landlord, clock, outbox):
    _, code = make_room(db, landlord)
    assert register(client, code, accepted_terms=False).status_code == 422
    assert register(client, "ZZZZ-ZZZZ").status_code == 404
    assert register(client, code, password="short").status_code == 422
    assert register(client, code, email="not-an-email").status_code == 422
    assert register(client, code).status_code == 201
    assert register(client, code, email="  JUAN@test.local ").status_code == 409


def test_register_cannot_choose_a_role(client, db, landlord, clock, outbox):
    _, code = make_room(db, landlord)
    token = register(client, code, role="LANDLORD").json()["access_token"]
    assert client.get("/v1/me", headers=bearer(token)).json()["role"] == "TENANT"


# ---- Landlord sign-up -------------------------------------------------------------------


def register_landlord(client, email="maria@test.local", **overrides):
    body = {
        "first_name": "Maria",
        "last_name": "Santos",
        "email": email,
        "password": "long-enough-pw",
        "accepted_terms": True,
        **overrides,
    }
    return client.post("/v1/auth/register-landlord", json=body)


def test_landlord_signup_is_unverified_until_the_code_is_entered(client, clock, outbox):
    res = register_landlord(client, role="ADMIN")  # a role in the body is ignored
    assert res.status_code == 201
    h = bearer(res.json()["access_token"])

    me = client.get("/v1/me", headers=h).json()
    assert me["role"] == "LANDLORD" and me["email_verified"] is False
    assert client.get("/v1/join-requests", headers=h).status_code == 403

    res = client.post("/v1/auth/verify-email", json={"code": last_code(outbox)}, headers=h)
    assert res.status_code == 204
    assert client.get("/v1/me", headers=h).json()["email_verified"] is True
    assert client.get("/v1/join-requests", headers=h).status_code == 200


def test_landlord_signup_needs_terms_and_a_new_email(client, clock, outbox):
    assert register_landlord(client, accepted_terms=False).status_code == 422
    assert register_landlord(client, password="short").status_code == 422
    assert register_landlord(client).status_code == 201
    assert register_landlord(client, email=" MARIA@test.local").status_code == 409


# ---- Email codes ------------------------------------------------------------------------


@pytest.fixture
def new_tenant(client, db, landlord, clock, outbox):
    _, code = make_room(db, landlord)
    return bearer(register(client, code).json()["access_token"])


def test_five_wrong_codes_lock_the_code(client, new_tenant, outbox):
    right = last_code(outbox)
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(5):
        res = client.post("/v1/auth/verify-email", json={"code": wrong}, headers=new_tenant)
        assert res.status_code == 400
    res = client.post("/v1/auth/verify-email", json={"code": right}, headers=new_tenant)
    assert res.status_code == 400 and "Too many tries" in res.json()["detail"]


def test_code_expires_after_15_minutes(client, new_tenant, outbox, clock):
    clock.advance(minutes=15, seconds=1)
    res = client.post("/v1/auth/verify-email", json={"code": last_code(outbox)}, headers=new_tenant)
    assert res.status_code == 400 and "expired" in res.json()["detail"]


def test_resend_waits_60_seconds_and_replaces_the_old_code(client, new_tenant, outbox, clock):
    first = last_code(outbox)
    res = client.post("/v1/auth/resend-verification", headers=new_tenant)
    assert res.status_code == 429 and res.headers["Retry-After"] == "60"

    clock.advance(seconds=61)
    assert client.post("/v1/auth/resend-verification", headers=new_tenant).status_code == 204
    second = last_code(outbox)
    if first != second:  # 1-in-a-million chance they are equal
        res = client.post("/v1/auth/verify-email", json={"code": first}, headers=new_tenant)
        assert res.status_code == 400
    res = client.post("/v1/auth/verify-email", json={"code": second}, headers=new_tenant)
    assert res.status_code == 204


def test_unverified_landlord_is_blocked_from_data(client, db):
    make_user(db, "new-landlord@test.local", Role.LANDLORD, verified=False)
    headers = auth_header(client, "new-landlord@test.local")
    assert client.get("/v1/me", headers=headers).status_code == 200
    assert client.get("/v1/properties", headers=headers).status_code == 403


# ---- Landlord decisions -----------------------------------------------------------------


@pytest.fixture
def pending_request(client, db, landlord, clock, outbox):
    room, code = make_room(db, landlord)
    make_user(db, "t@test.local", Role.TENANT)
    res = client.post("/v1/join-requests", json={"code": code}, headers=auth_header(client, "t@test.local"))
    assert res.status_code == 201
    return room, code, res.json()["id"]


def test_scanning_twice_returns_the_same_request(client, pending_request):
    _, code, request_id = pending_request
    res = client.post("/v1/join-requests", json={"code": code}, headers=auth_header(client, "t@test.local"))
    assert res.status_code == 200 and res.json()["id"] == request_id


def test_other_landlords_and_tenants_cannot_answer(client, db, pending_request):
    _, _, request_id = pending_request
    make_user(db, "other@test.local", Role.LANDLORD)
    url = f"/v1/join-requests/{request_id}/approve"
    assert client.post(url, headers=auth_header(client, "other@test.local")).status_code == 404
    assert client.post(url, headers=auth_header(client, "t@test.local")).status_code == 403
    assert client.get("/v1/join-requests", headers=auth_header(client, "other@test.local")).json() == []


def test_approving_twice_is_refused_and_creates_one_assignment(client, db, pending_request):
    room, code, request_id = pending_request
    landlord_h = auth_header(client, "landlord@test.local")
    assert client.post(f"/v1/join-requests/{request_id}/approve", headers=landlord_h).status_code == 200
    assert client.post(f"/v1/join-requests/{request_id}/approve", headers=landlord_h).status_code == 409
    assert db.query(TenantAssignment).filter_by(room_id=room.room_id).count() == 1
    # Already living there: scanning again is refused instead of making a new request.
    res = client.post("/v1/join-requests", json={"code": code}, headers=auth_header(client, "t@test.local"))
    assert res.status_code == 409


def test_decline_gives_no_access_and_tenant_can_ask_again(client, db, pending_request, outbox):
    _, code, request_id = pending_request
    tenant_h = auth_header(client, "t@test.local")
    res = client.post(f"/v1/join-requests/{request_id}/decline", headers=auth_header(client, "landlord@test.local"))
    assert res.json()["status"] == "DECLINED"
    assert "not approved" in outbox[-1][1]
    assert db.query(TenantAssignment).count() == 0
    assert client.get("/v1/units", headers=tenant_h).json() == []

    again = client.post("/v1/join-requests", json={"code": code}, headers=tenant_h)
    assert again.status_code == 201 and again.json()["id"] != request_id
    statuses = [r.status for r in db.query(JoinRequest).order_by(JoinRequest.created_at)]
    assert sorted(statuses) == [JoinRequestStatus.DECLINED, JoinRequestStatus.PENDING]


def test_landlord_cannot_approve_overlapping_room_occupancy(client, db, pending_request):
    room, code, request_id = pending_request
    make_user(db, "second@test.local", Role.TENANT)
    second = client.post("/v1/join-requests", json={"code": code}, headers=auth_header(client, "second@test.local"))
    owner = auth_header(client, "landlord@test.local")
    assert client.post(f"/v1/join-requests/{request_id}/approve", headers=owner).status_code == 200
    assert client.post(f"/v1/join-requests/{second.json()['id']}/approve", headers=owner).status_code == 409
    assert db.query(TenantAssignment).filter_by(room_id=room.room_id).count() == 1


def test_rotation_and_removal_revoke_access_immediately(client, db, pending_request):
    room, code, request_id = pending_request
    owner = auth_header(client, "landlord@test.local")
    tenant = auth_header(client, "t@test.local")
    invite = f"/v1/rooms/{room.room_id}/join-code"
    fresh = client.post(invite, headers=owner).json()
    assert client.post(f"/v1/join-requests/{request_id}/approve", headers=owner).status_code == 409
    request = client.post("/v1/join-requests", json={"code": fresh["code"]}, headers=tenant).json()
    assert client.post(f"/v1/join-requests/{request['id']}/approve", headers=owner).status_code == 200
    assert client.post(invite, headers=owner).status_code == 409
    assert client.post("/v1/join-codes/check", json={"code": fresh["code"]}).status_code == 404
    info = client.get(f"/v1/properties/{room.property_id}/rooms", headers=owner).json()["rooms"][0]
    assert info["tenant_name"] and info["assignment_id"]
    removal = f"/v1/rooms/{room.room_id}/tenants/{info['assignment_id']}"
    make_user(db, "other@test.local", Role.LANDLORD)
    assert client.delete(removal, headers=auth_header(client, "other@test.local")).status_code == 404
    assert client.delete(removal, headers=owner).status_code == 204
    assert client.get("/v1/units", headers=tenant).json() == []
    assert client.get(f"/v1/units/{room.room_id}/summary", headers=tenant).status_code == 404
    assert client.post("/v1/join-requests", json={"code": fresh["code"]}, headers=tenant).status_code == 404
    new = client.post(invite, headers=owner).json()
    make_user(db, "replacement@test.local", Role.TENANT)
    new_tenant = auth_header(client, "replacement@test.local")
    req = client.post("/v1/join-requests", json={"code": new["code"]}, headers=new_tenant).json()
    assert client.post(f"/v1/join-requests/{req['id']}/approve", headers=owner).status_code == 200
    assert client.delete(removal, headers=owner).status_code == 404
    assert len(client.get("/v1/units", headers=new_tenant).json()) == 1
