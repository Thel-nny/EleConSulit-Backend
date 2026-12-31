"""User story: a landlord maintains their property's units and billing settings.

Criterion 1: property, unit and submeter details are saved under that landlord's property.
Criterion 2: preparing a billing cycle uses the property's saved cutoff day and provider.
Criterion 3: another landlord's property can't be read or edited.
(Criterion 4, the Home "+ Add" and quick-actions menu, is in the mobile app.)
"""

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.main import app
from app.models import (
    BillingPeriod,
    BillingPeriodStatus,
    MeterReading,
    Property,
    ReadingSource,
    ReadingStatus,
    Role,
    Room,
    Submeter,
    UtilityRate,
)
from app.services.landlord_billing import billing_cycles
from tests.conftest import auth_header, make_user

# 10:00 on 10 June 2026 in Manila == 02:00 UTC.
NOW = datetime(2026, 6, 10, 2, 0, tzinfo=timezone.utc)

PROPERTY = {
    "name": "Casa Verde",
    "address": "Jaro, Iloilo City",
    "contact_number": "0917 123 4567",
    "utility_provider": "CENECO",
    "cutoff_day": 15,
}
SUBMETER = {
    "serial_number": "SM-001",
    "meter_type": "DIGITAL_WHEEL",
    "num_digits": 6,
    "decimal_places": 1,
    "max_load_kw": "3.50",
    "initial_reading_kwh": "1234.5",
    "initial_reading_date": "2026-06-01",
}


@pytest.fixture(autouse=True)
def frozen_clock():
    app.dependency_overrides[get_now] = lambda: NOW
    yield
    app.dependency_overrides.pop(get_now, None)


@pytest.fixture
def landlords(db: Session):
    a = make_user(db, "landlord.a@test.local", Role.LANDLORD)
    b = make_user(db, "landlord.b@test.local", Role.LANDLORD)
    admin = make_user(db, "admin@test.local", Role.ADMIN)
    make_user(db, "tenant@test.local", Role.TENANT)
    # Admin rates for two providers, so we can see which one a cycle picked.
    db.add_all(
        [
            UtilityRate(provider="MORE Power", rate_per_kwh=Decimal("12.3800"), effective_from=date(2026, 1, 1), updated_by=admin.user_id),
            UtilityRate(provider="CENECO", rate_per_kwh=Decimal("14.2537"), effective_from=date(2026, 1, 1), updated_by=admin.user_id),
        ]
    )
    db.commit()
    return a, b


def register(client: TestClient, email: str, **overrides) -> dict:
    res = client.post("/v1/properties", json={**PROPERTY, **overrides}, headers=auth_header(client, email))
    assert res.status_code == 201, res.text
    return res.json()


# ---- Criterion 1: details are saved under the landlord's property ------------------------


def test_property_room_and_submeter_are_kept_under_the_landlords_property(client, db, landlords):
    landlord_a, _ = landlords
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")

    room = client.post(
        f"/v1/properties/{prop['id']}/rooms", json={"name": "Room A1", "submeter": SUBMETER}, headers=headers
    )
    assert room.status_code == 201, room.text
    no_meter = client.post(f"/v1/properties/{prop['id']}/rooms", json={"name": "Room A2"}, headers=headers)
    assert no_meter.status_code == 201

    # Read back through the API: the whole tree, in one place.
    detail = client.get(f"/v1/properties/{prop['id']}", headers=headers).json()
    assert detail["utility_provider"] == "CENECO" and detail["cutoff_day"] == 15
    assert [r["name"] for r in detail["rooms"]] == ["Room A1", "Room A2"]
    meter = detail["rooms"][0]["submeter"]
    assert meter["serial_number"] == "SM-001"
    assert Decimal(meter["initial_reading_kwh"]) == Decimal("1234.5")
    assert meter["has_readings"] is False
    assert detail["rooms"][1]["submeter"] is None

    # And in the database: landlord -> property -> room -> submeter.
    saved = db.get(Property, uuid.UUID(prop["id"]))
    assert saved.landlord_id == landlord_a.user_id
    rooms = db.scalars(select(Room).where(Room.property_id == saved.property_id)).all()
    assert len(rooms) == 2
    submeter = db.scalar(select(Submeter).where(Submeter.room_id == uuid.UUID(room.json()["id"])))
    assert submeter is not None and submeter.room.property.landlord_id == landlord_a.user_id

    listed = client.get("/v1/properties", headers=headers).json()
    assert listed == [
        {
            "id": prop["id"],
            "name": "Casa Verde",
            "address": "Jaro, Iloilo City",
            "room_count": 2,
            "utility_provider": "CENECO",
            "cutoff_day": 15,
        }
    ]


def test_a_landlord_id_in_the_body_is_ignored(client, db, landlords):
    landlord_a, landlord_b = landlords
    prop = register(client, "landlord.a@test.local", landlord_id=str(landlord_b.user_id))
    assert db.get(Property, uuid.UUID(prop["id"])).landlord_id == landlord_a.user_id


def test_submeter_can_be_added_later_and_edited(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    room = client.post(f"/v1/properties/{prop['id']}/rooms", json={"name": "A1"}, headers=headers).json()
    url = f"/v1/properties/{prop['id']}/rooms/{room['id']}/submeter"

    assert client.put(url, json=SUBMETER, headers=headers).status_code == 200
    res = client.put(url, json={**SUBMETER, "max_load_kw": "5.00", "serial_number": ""}, headers=headers)
    assert res.status_code == 200
    assert res.json()["submeter"]["max_load_kw"] == "5.00"
    assert res.json()["submeter"]["serial_number"] is None


def test_submeter_face_is_locked_once_it_has_readings(client, db, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    room = client.post(
        f"/v1/properties/{prop['id']}/rooms", json={"name": "A1", "submeter": SUBMETER}, headers=headers
    ).json()
    db.add(
        MeterReading(
            submeter_id=uuid.UUID(room["submeter"]["id"]),
            source=ReadingSource.MANUAL,
            reading_kwh=Decimal("1240.0"),
            status=ReadingStatus.ACCEPTED,
            captured_at=datetime(2026, 6, 5, 2, 0, tzinfo=timezone.utc),
        )
    )
    db.commit()
    url = f"/v1/properties/{prop['id']}/rooms/{room['id']}/submeter"

    changed = client.put(url, json={**SUBMETER, "initial_reading_kwh": "1000.0"}, headers=headers)
    assert changed.status_code == 409
    # Fields bills don't depend on can still change.
    ok = client.put(url, json={**SUBMETER, "max_load_kw": "4.00"}, headers=headers)
    assert ok.status_code == 200 and ok.json()["submeter"]["has_readings"] is True


def test_room_names_are_unique_within_a_property(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    url = f"/v1/properties/{prop['id']}/rooms"
    first = client.post(url, json={"name": "A1"}, headers=headers).json()
    assert client.post(url, json={"name": "a1"}, headers=headers).status_code == 409
    second = client.post(url, json={"name": "A2"}, headers=headers).json()
    rename = client.patch(f"{url}/{second['id']}", json={"name": "A1"}, headers=headers)
    assert rename.status_code == 409
    # Renaming a room to its own name is fine.
    assert client.patch(f"{url}/{first['id']}", json={"name": "A1"}, headers=headers).status_code == 200


@pytest.mark.parametrize(
    "submeter",
    [
        {**SUBMETER, "initial_reading_kwh": "123456.0"},  # 6 digits with 1 decimal: max 99999.9
        {**SUBMETER, "initial_reading_kwh": "12.34"},  # more decimals than the meter shows
        {**SUBMETER, "decimal_places": 6},
        {**SUBMETER, "max_load_kw": "0"},
        {**SUBMETER, "initial_reading_date": "2026-07-01"},  # future
    ],
)
def test_impossible_submeter_details_are_refused(client, landlords, submeter):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    res = client.post(f"/v1/properties/{prop['id']}/rooms", json={"name": "A1", "submeter": submeter}, headers=headers)
    assert res.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {**PROPERTY, "name": "  "},
        {**PROPERTY, "cutoff_day": 0},
        {**PROPERTY, "cutoff_day": 32},
        {k: v for k, v in PROPERTY.items() if k != "cutoff_day"},
        {**PROPERTY, "contact_number": "call me"},
    ],
)
def test_invalid_property_is_refused(client, landlords, body):
    res = client.post("/v1/properties", json=body, headers=auth_header(client, "landlord.a@test.local"))
    assert res.status_code == 422


def test_billing_settings_can_be_changed_but_not_cleared(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    url = f"/v1/properties/{prop['id']}"
    res = client.patch(url, json={"cutoff_day": 31, "utility_provider": "MORE Power"}, headers=headers)
    assert res.status_code == 200
    assert (res.json()["cutoff_day"], res.json()["utility_provider"]) == (31, "MORE Power")
    assert res.json()["name"] == "Casa Verde"  # fields not sent stay as they were
    assert client.patch(url, json={"cutoff_day": None}, headers=headers).status_code == 422


# ---- Criterion 2: the billing cycle uses the saved settings ------------------------------


def test_prepared_cycle_uses_the_saved_cutoff_day_and_provider(client, db, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")  # CENECO, cutoff day 15

    res = client.post(f"/v1/properties/{prop['id']}/billing-periods", headers=headers)
    assert res.status_code == 201, res.text
    cycle = res.json()
    # Today is 10 June: the cycle containing it runs 16 May - 15 June.
    assert (cycle["start_date"], cycle["end_date"]) == ("2026-05-16", "2026-06-15")
    assert cycle["provider"] == "CENECO"
    assert cycle["rate_per_kwh"] == "14.2537"  # CENECO's rate, not MORE Power's
    assert cycle["rate_source"] == "utility_rate"
    assert cycle["status"] == "OPEN"

    saved = db.get(BillingPeriod, uuid.UUID(cycle["id"]))
    rate = db.get(UtilityRate, saved.utility_rate_id)
    assert rate.provider == "CENECO"


def test_landlord_can_schedule_explicit_billing_dates(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    url = f"/v1/properties/{prop['id']}/billing-periods"

    def schedule(start, end):
        return client.post(url, json={"start_date": start, "end_date": end}, headers=headers)

    assert schedule("2026-05-31", "2026-06-30").status_code == 422
    assert schedule("2026-06-20", "2026-06-19").status_code == 422
    first = schedule("2026-06-10", "2026-06-25")
    assert first.status_code == 201
    assert (first.json()["start_date"], first.json()["end_date"]) == ("2026-06-10", "2026-06-25")
    assert schedule("2026-06-25", "2026-07-31").status_code == 409
    assert schedule("2026-07-01", "2026-07-31").status_code == 201


def test_edit_cycle_and_remove_only_upcoming_cycles(client, landlords):
    owner = "landlord.a@test.local"
    headers = auth_header(client, owner)
    other = auth_header(client, "landlord.b@test.local")
    prop = register(client, owner)
    base = f"/v1/properties/{prop['id']}/billing-periods"
    past = client.post(base, json={"start_date": "2026-06-01", "end_date": "2026-06-09"}, headers=headers).json()
    first = {"start_date": "2026-06-10", "end_date": "2026-06-30"}
    second = {"start_date": "2026-07-01", "end_date": "2026-07-31"}
    cycle = client.post(base, json=first, headers=headers).json()
    following = client.post(base, json=second, headers=headers).json()
    url = f"/v1/billing-periods/{cycle['id']}"
    revised = {"start_date": "2026-06-10", "end_date": "2026-06-28"}

    assert cycle["can_manage"]
    assert client.patch(url, json=revised, headers=other).status_code == 404
    assert client.delete(url, headers=other).status_code == 404
    assert client.patch(url, json={**first, "end_date": "2026-07-01"}, headers=headers).status_code == 409
    saved = client.patch(url, json=revised, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["id"] == cycle["id"]
    assert saved.json()["start_date"] == revised["start_date"]
    assert saved.json()["end_date"] == revised["end_date"]
    assert client.delete(url, headers=headers).status_code == 409
    assert client.delete(f"/v1/billing-periods/{past['id']}", headers=headers).status_code == 409
    following_url = f"/v1/billing-periods/{following['id']}"
    assert client.delete(following_url, headers=other).status_code == 404
    assert client.delete(following_url, headers=headers).status_code == 204
    assert [p["id"] for p in client.get(base, headers=headers).json()] == [cycle["id"], past["id"]]


def test_year_schedule_saves_confirmed_ranges_together(client, landlords):
    owner = "landlord.a@test.local"
    headers = auth_header(client, owner)
    other = auth_header(client, "landlord.b@test.local")
    prop = register(client, owner)
    base = f"/v1/properties/{prop['id']}/billing-periods"
    url = f"{base}/year-schedule"
    initial = {"start_date": "2026-06-10", "end_date": "2026-07-12"}
    existing = client.post(base, json=initial, headers=headers).json()
    periods = [
        {"start_date": "2026-07-13", "end_date": "2026-07-31"},
        {"start_date": "2026-08-01", "end_date": "2026-08-31"},
        {"start_date": "2026-09-01", "end_date": "2026-09-30"},
        {"start_date": "2026-10-01", "end_date": "2026-10-31"},
        {"start_date": "2026-11-01", "end_date": "2026-11-30"},
        {"start_date": "2026-12-01", "end_date": "2026-12-31"},
    ]
    assert client.post(url, json={"periods": periods}, headers=other).status_code == 404
    assert client.post(url, json={"periods": periods[:-1]}, headers=headers).status_code == 409
    assert [p["id"] for p in client.get(base, headers=headers).json()] == [existing["id"]]

    saved = client.post(url, json={"periods": periods}, headers=headers)
    assert saved.status_code == 201, saved.text
    assert [{k: cycle[k] for k in ("start_date", "end_date")} for cycle in saved.json()] == periods
    assert client.post(url, json={"periods": periods}, headers=headers).status_code == 409
    assert len(client.get(base, headers=headers).json()) == 7


def test_changed_settings_apply_to_the_next_cycle(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    url = f"/v1/properties/{prop['id']}/billing-periods"
    client.post(url, headers=headers)  # 16 May - 15 June, CENECO

    client.patch(f"/v1/properties/{prop['id']}", json={"cutoff_day": 31, "utility_provider": "MORE Power"}, headers=headers)
    nxt = client.post(url, headers=headers).json()
    # Starts right after the last one (no gap), ends on the NEW cutoff, uses the NEW provider.
    assert (nxt["start_date"], nxt["end_date"]) == ("2026-06-16", "2026-06-30")
    assert (nxt["provider"], nxt["rate_per_kwh"]) == ("MORE Power", "12.3800")

    cycles = client.get(url, headers=headers).json()
    assert [c["start_date"] for c in cycles] == ["2026-06-16", "2026-05-16"]  # newest first


def test_only_one_cycle_can_be_scheduled_ahead(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    url = f"/v1/properties/{prop['id']}/billing-periods"
    assert client.post(url, headers=headers).status_code == 201  # current
    assert client.post(url, headers=headers).status_code == 201  # next, starts 16 June
    assert client.post(url, headers=headers).status_code == 409


def test_cycle_needs_a_cutoff_day(client, db, landlords):
    landlord_a, _ = landlords
    prop = Property(landlord_id=landlord_a.user_id, name="Old", address="Iloilo")  # from before cutoff was required
    db.add(prop)
    db.commit()
    res = client.post(
        f"/v1/properties/{prop.property_id}/billing-periods", headers=auth_header(client, "landlord.a@test.local")
    )
    assert res.status_code == 409


def test_unknown_provider_gives_a_cycle_without_a_rate(client, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local", utility_provider="Iloilo Electric Co-op")
    cycle = client.post(f"/v1/properties/{prop['id']}/billing-periods", headers=headers).json()
    assert cycle["provider"] == "Iloilo Electric Co-op"
    assert cycle["rate_per_kwh"] is None and cycle["rate_source"] is None


def test_closing_a_cycle_after_cutoff_prepares_the_next(client, db, landlords):
    headers = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local", cutoff_day=5)
    cycle = client.post(f"/v1/properties/{prop['id']}/billing-periods", headers=headers).json()
    assert (cycle["start_date"], cycle["end_date"]) == ("2026-06-06", "2026-07-05")

    early = client.post(f"/v1/billing-periods/{cycle['id']}/close", headers=headers)
    assert early.status_code == 409  # cutoff (5 July) hasn't passed on 10 June

    saved = db.get(BillingPeriod, uuid.UUID(cycle["id"]))  # pretend it was last month's cycle
    saved.start_date, saved.end_date = date(2026, 5, 6), date(2026, 6, 5)
    db.commit()
    res = client.post(f"/v1/billing-periods/{cycle['id']}/close", headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["start_date"] == "2026-06-06"
    assert db.get(BillingPeriod, uuid.UUID(cycle["id"])).status == BillingPeriodStatus.AWAITING_MAIN_BILL
    assert client.post(f"/v1/billing-periods/{cycle['id']}/close", headers=headers).status_code == 409


@pytest.mark.parametrize(
    ("cutoff", "today", "previous_end", "expected"),
    [
        (31, date(2026, 6, 10), None, (date(2026, 6, 1), date(2026, 6, 30))),  # 31 = month end
        (31, date(2026, 2, 10), None, (date(2026, 2, 1), date(2026, 2, 28))),
        (15, date(2026, 1, 20), None, (date(2026, 1, 16), date(2026, 2, 15))),
        (15, date(2026, 1, 10), None, (date(2025, 12, 16), date(2026, 1, 15))),  # crosses the year
        (30, date(2026, 3, 10), date(2026, 2, 28), (date(2026, 3, 1), date(2026, 3, 30))),
        (31, date(2026, 6, 10), date(2026, 6, 30), (date(2026, 7, 1), date(2026, 7, 31))),
    ],
)
def test_period_dates(cutoff, today, previous_end, expected):
    assert billing_cycles.period_dates(cutoff, today, previous_end) == expected


# ---- Criterion 3: another landlord's property is refused ---------------------------------


def test_another_landlords_property_cant_be_seen_or_edited(client, db, landlords):
    prop = register(client, "landlord.a@test.local")
    headers_a = auth_header(client, "landlord.a@test.local")
    room = client.post(
        f"/v1/properties/{prop['id']}/rooms", json={"name": "A1", "submeter": SUBMETER}, headers=headers_a
    ).json()
    cycle = client.post(f"/v1/properties/{prop['id']}/billing-periods", headers=headers_a).json()

    other = auth_header(client, "landlord.b@test.local")
    base = f"/v1/properties/{prop['id']}"
    attempts = [
        client.get(base, headers=other),
        client.patch(base, json={"name": "Taken over", "cutoff_day": 1}, headers=other),
        client.post(f"{base}/rooms", json={"name": "Sneaky"}, headers=other),
        client.patch(f"{base}/rooms/{room['id']}", json={"name": "Renamed"}, headers=other),
        client.put(f"{base}/rooms/{room['id']}/submeter", json=SUBMETER, headers=other),
        client.get(f"{base}/billing-periods", headers=other),
        client.post(f"{base}/billing-periods", headers=other),
        client.post(f"/v1/billing-periods/{cycle['id']}/close", headers=other),
    ]
    # 404, not 403: the other landlord can't even tell the property exists.
    assert [r.status_code for r in attempts] == [404] * len(attempts)
    assert client.get("/v1/properties", headers=other).json() == []

    db.expire_all()
    saved = db.get(Property, uuid.UUID(prop["id"]))
    assert (saved.name, saved.cutoff_day) == ("Casa Verde", 15)  # nothing changed
    assert [r.name for r in saved.rooms] == ["A1"]


def test_a_room_cant_be_reached_through_someone_elses_property(client, landlords):
    """Landlord B uses their OWN property id with landlord A's room id."""
    prop_a = register(client, "landlord.a@test.local")
    room_a = client.post(
        f"/v1/properties/{prop_a['id']}/rooms", json={"name": "A1"}, headers=auth_header(client, "landlord.a@test.local")
    ).json()
    prop_b = register(client, "landlord.b@test.local")
    res = client.patch(
        f"/v1/properties/{prop_b['id']}/rooms/{room_a['id']}",
        json={"name": "Mine now"},
        headers=auth_header(client, "landlord.b@test.local"),
    )
    assert res.status_code == 404


@pytest.mark.parametrize("email", ["tenant@test.local", "admin@test.local"])
def test_only_landlords_maintain_properties(client, landlords, email):
    headers = auth_header(client, email)
    assert client.post("/v1/properties", json=PROPERTY, headers=headers).status_code == 403


def test_signed_out_users_are_refused(client, landlords):
    assert client.post("/v1/properties", json=PROPERTY).status_code == 401


def test_subscription_slots_are_scoped_and_expire(client, db, landlords):
    owner = auth_header(client, "landlord.a@test.local")
    admin = auth_header(client, "admin@test.local")
    prop = register(client, "landlord.a@test.local")
    assert client.post("/v1/properties", json=PROPERTY, headers=owner).status_code == 403
    rooms = f"/v1/properties/{prop['id']}/rooms"
    for n in range(5):
        assert client.post(rooms, json={"name": str(n)}, headers=owner).status_code == 201
    assert client.post(rooms, json={"name": "6"}, headers=owner).status_code == 403
    for suffix in ["", "?property_id=" + prop["id"]]:
        for _ in range(2):
            assert client.post("/v1/subscriptions" + suffix, headers=owner).json()["pending"]
        url = "/v1/admin/subscriptions"
        pending = client.get(url, headers=admin).json()
        assert len(pending) == 1
        body = {"expires_at": "2026-06-12T12:00:00Z"}
        url += "/" + pending[0]["id"]
        assert client.put(url, json=body, headers=owner).status_code == 403
        assert client.put(url, json=body, headers=admin).status_code == 200
        assert client.put(url, json=body, headers=admin).status_code == 409
        if not suffix:
            second = register(client, "landlord.a@test.local", name="Other")
            assert client.post(rooms, json={"name": "6"}, headers=owner).status_code == 403
    assert client.post(rooms, json={"name": "6"}, headers=owner).status_code == 201
    assert client.get("/v1/capacity?property_id=" + second["id"], headers=owner).json()["limit"] == 5
    app.dependency_overrides[get_now] = lambda: NOW.replace(day=14)
    assert client.get("/v1/capacity", headers=owner).json()["limit"] == 1
    assert len(client.get(rooms, headers=owner).json()["rooms"]) == 6


def test_room_health_only_counts_recent_accepted_device_readings(client, db, landlords):
    from datetime import timedelta
    from app.models import Device
    owner = auth_header(client, "landlord.a@test.local")
    prop = register(client, "landlord.a@test.local")
    url = f"/v1/properties/{prop['id']}/rooms"
    room = client.post(url, json={"name": "204", "submeter": SUBMETER}, headers=owner).json()
    assert client.get(url, headers=auth_header(client, "landlord.b@test.local")).status_code == 404

    def health():
        return client.get(url, headers=owner).json()["rooms"][0]["health"]

    assert health() == "UNPAIRED"
    meter = uuid.UUID(room["submeter"]["id"])
    device = Device(submeter_id=meter, serial_number="camera", device_key_hash="a" * 64)
    db.add(device)
    db.flush()
    db.add(MeterReading(submeter_id=meter, source=ReadingSource.MANUAL, reading_kwh=1235,
                        captured_at=NOW, status=ReadingStatus.ACCEPTED))
    db.commit()
    assert health() == "WAITING"
    db.add(MeterReading(submeter_id=meter, device_id=device.device_id, source=ReadingSource.DEVICE,
                        reading_kwh=1235, captured_at=NOW - timedelta(minutes=1), status=ReadingStatus.ACCEPTED))
    db.commit()
    assert health() == "READING"
    app.dependency_overrides[get_now] = lambda: NOW + timedelta(days=2)
    assert health() == "STALE"
