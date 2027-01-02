"""Criterion 4 (access control) and criterion 6 (summary contract)."""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.main import app
from app.models import (
    Forecast,
    ForecastStatus,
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

# 10:00 on 5 Dec 2026 in Manila (UTC+8) == 02:00 UTC.
NOW = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 5)
MIDNIGHT_UTC = datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)  # 00:00 Manila on 5 Dec


@pytest.fixture(autouse=True)
def frozen_clock():
    app.dependency_overrides[get_now] = lambda: NOW
    yield
    app.dependency_overrides.pop(get_now, None)


@dataclass
class World:
    room_a: Room
    room_b: Room
    submeter_a: Submeter
    tenant_a_id: uuid.UUID


def make_room(db: Session, landlord_id: uuid.UUID, name: str, with_submeter: bool = True) -> Room:
    prop = Property(landlord_id=landlord_id, name=f"{name} Boarding House", address="Iloilo City")
    room = Room(property=prop, name=name)
    db.add_all([prop, room])
    if with_submeter:
        db.add(
            Submeter(
                room=room,
                meter_type=MeterType.DIGITAL_WHEEL,
                num_digits=5,
                decimal_places=1,
                max_load_kw=Decimal("3.00"),
                initial_reading_kwh=Decimal("1000.000"),
                initial_reading_date=date(2026, 11, 1),
            )
        )
    db.commit()
    return room


@pytest.fixture
def world(db: Session) -> World:
    landlord_a = make_user(db, "landlord.a@test.local", Role.LANDLORD)
    landlord_b = make_user(db, "landlord.b@test.local", Role.LANDLORD)
    tenant_a = make_user(db, "tenant.a@test.local", Role.TENANT)
    tenant_b = make_user(db, "tenant.b@test.local", Role.TENANT)
    former = make_user(db, "former@test.local", Role.TENANT)
    future = make_user(db, "future@test.local", Role.TENANT)
    make_user(db, "admin@test.local", Role.ADMIN)

    room_a = make_room(db, landlord_a.user_id, "A1")
    room_b = make_room(db, landlord_b.user_id, "B1")
    db.add_all(
        [
            TenantAssignment(tenant_id=tenant_a.user_id, room_id=room_a.room_id, start_date=date(2026, 11, 1)),
            TenantAssignment(tenant_id=tenant_b.user_id, room_id=room_b.room_id, start_date=date(2026, 11, 1)),
            TenantAssignment(
                tenant_id=former.user_id,
                room_id=room_a.room_id,
                start_date=date(2026, 6, 1),
                end_date=date(2026, 10, 31),
            ),
            TenantAssignment(tenant_id=future.user_id, room_id=room_a.room_id, start_date=date(2027, 1, 1)),
        ]
    )
    db.commit()
    return World(
        room_a=room_a,
        room_b=room_b,
        submeter_a=room_a.submeter,
        tenant_a_id=tenant_a.user_id,
    )


def summary(client, email: str, room: Room):
    return client.get(f"/v1/units/{room.room_id}/summary", headers=auth_header(client, email))


def add_reading(db, submeter, kwh, at, status=ReadingStatus.ACCEPTED):
    db.add(
        MeterReading(
            submeter_id=submeter.submeter_id,
            source=ReadingSource.DEVICE,
            reading_kwh=None if kwh is None else Decimal(kwh),
            status=status,
            captured_at=at,
        )
    )
    db.commit()


# ---------------------------------------------------------------- criterion 4


@pytest.mark.parametrize(
    "email, room_attr, expected",
    [
        ("landlord.a@test.local", "room_a", 200),  # own property
        ("landlord.a@test.local", "room_b", 404),  # other landlord's property
        ("tenant.a@test.local", "room_a", 200),  # active assignment
        ("tenant.a@test.local", "room_b", 404),  # cross-tenant
        ("tenant.b@test.local", "room_a", 404),  # cross-tenant
        ("former@test.local", "room_a", 404),  # assignment ended
        ("future@test.local", "room_a", 404),  # assignment not started
        ("admin@test.local", "room_b", 200),  # admin sees all
    ],
)
def test_unit_summary_access(client, world, email, room_attr, expected):
    assert summary(client, email, getattr(world, room_attr)).status_code == expected


def test_unknown_unit_and_foreign_unit_look_the_same(client, world):
    foreign = summary(client, "tenant.a@test.local", world.room_b)
    missing = client.get(
        f"/v1/units/{uuid.uuid4()}/summary", headers=auth_header(client, "tenant.a@test.local")
    )
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_summary_requires_login(client, world):
    assert client.get(f"/v1/units/{world.room_a.room_id}/summary").status_code == 401


def test_unit_list_only_shows_own_units(client, world):
    def ids(email):
        res = client.get("/v1/units", headers=auth_header(client, email))
        assert res.status_code == 200
        return {u["id"] for u in res.json()}

    a, b = str(world.room_a.room_id), str(world.room_b.room_id)
    assert ids("landlord.a@test.local") == {a}
    assert ids("tenant.b@test.local") == {b}
    assert ids("former@test.local") == set()
    assert ids("admin@test.local") == {a, b}


@pytest.mark.parametrize(
    "email, expected", [("tenant.a@test.local", 403), ("admin@test.local", 403)]
)
def test_properties_is_landlord_only(client, world, email, expected):
    assert client.get("/v1/properties", headers=auth_header(client, email)).status_code == expected


def test_landlord_sees_only_own_properties(client, world):
    res = client.get("/v1/properties", headers=auth_header(client, "landlord.a@test.local"))
    assert res.status_code == 200
    assert [p["name"] for p in res.json()] == ["A1 Boarding House"]
    assert res.json()[0]["room_count"] == 1


# ---------------------------------------------------------------- criterion 6


def test_no_readings_yet(client, world):
    body = summary(client, "tenant.a@test.local", world.room_a).json()
    assert body["reading_status"] == "none"
    assert body["cumulative_kwh"] is None
    assert body["consumption_today_kwh"] is None
    assert body["reading_at"] is None
    assert body["has_pending_review"] is False
    assert body["forecast"] == {
        "status": "insufficient_data",
        "mean_php": None,
        "lower_php": None,
        "upper_php": None,
        "period_end": None,
    }


def test_fresh_reading_with_today_consumption(client, db, world):
    add_reading(db, world.submeter_a, "1200.5", MIDNIGHT_UTC - timedelta(hours=1))  # yesterday
    add_reading(db, world.submeter_a, "1203.75", NOW - timedelta(minutes=30))  # today

    body = summary(client, "tenant.a@test.local", world.room_a).json()
    assert body["reading_status"] == "fresh"
    assert body["cumulative_kwh"] == "1203.750"  # decimal as string, 3 places
    assert body["consumption_today_kwh"] == "3.250"
    assert body["reading_at"] == "2026-12-05T01:30:00Z"  # ISO, UTC


def test_stale_reading_has_no_today_consumption(client, db, world):
    add_reading(db, world.submeter_a, "1200.0", NOW - timedelta(days=2))

    body = summary(client, "tenant.a@test.local", world.room_a).json()
    assert body["reading_status"] == "stale"
    assert body["cumulative_kwh"] == "1200.000"  # last valid reading still shown
    assert body["consumption_today_kwh"] is None


def test_reading_just_past_the_stale_limit(client, db, world):
    add_reading(db, world.submeter_a, "1200.0", NOW - timedelta(minutes=181))
    assert summary(client, "tenant.a@test.local", world.room_a).json()["reading_status"] == "stale"


def test_first_reading_today_uses_initial_reading(client, db, world):
    add_reading(db, world.submeter_a, "1004.0", NOW - timedelta(minutes=5))
    body = summary(client, "tenant.a@test.local", world.room_a).json()
    assert body["consumption_today_kwh"] == "4.000"  # 1004 - initial 1000


def test_flagged_and_pending_readings_are_never_shown(client, db, world):
    add_reading(db, world.submeter_a, "1200.0", NOW - timedelta(hours=1))
    add_reading(db, world.submeter_a, "9999.0", NOW - timedelta(minutes=20), ReadingStatus.FLAGGED)
    add_reading(db, world.submeter_a, None, NOW - timedelta(minutes=10), ReadingStatus.PENDING)

    body = summary(client, "tenant.a@test.local", world.room_a).json()
    assert body["cumulative_kwh"] == "1200.000"
    assert body["has_pending_review"] is True


def test_old_flagged_reading_does_not_count_as_pending(client, db, world):
    add_reading(db, world.submeter_a, "1100.0", NOW - timedelta(hours=5), ReadingStatus.FLAGGED)
    add_reading(db, world.submeter_a, "1200.0", NOW - timedelta(hours=1))
    assert summary(client, "tenant.a@test.local", world.room_a).json()["has_pending_review"] is False


def test_rejected_only_is_none(client, db, world):
    add_reading(db, world.submeter_a, "5.0", NOW - timedelta(minutes=5), ReadingStatus.REJECTED)
    body = summary(client, "tenant.a@test.local", world.room_a).json()
    assert body["reading_status"] == "none"
    assert body["has_pending_review"] is False


def add_forecast(db, submeter, status, mean=None, low=None, high=None, period_end=date(2026, 12, 31)):
    db.add(
        Forecast(
            submeter_id=submeter.submeter_id,
            period_start=date(2026, 12, 1),
            period_end=period_end,
            status=status,
            projected_cost_mean=mean,
            projected_cost_low=low,
            projected_cost_high=high,
        )
    )
    db.commit()


def test_ready_forecast_is_a_range_of_strings(client, db, world):
    add_forecast(db, world.submeter_a, ForecastStatus.READY, Decimal("850.5"), Decimal("780"), Decimal("920.25"))
    forecast = summary(client, "tenant.a@test.local", world.room_a).json()["forecast"]
    assert forecast == {
        "status": "ready",
        "mean_php": "850.50",
        "lower_php": "780.00",
        "upper_php": "920.25",
        "period_end": "2026-12-31",
    }


def test_insufficient_data_forecast_has_null_amounts(client, db, world):
    add_forecast(db, world.submeter_a, ForecastStatus.INSUFFICIENT_DATA)
    forecast = summary(client, "tenant.a@test.local", world.room_a).json()["forecast"]
    assert forecast["status"] == "insufficient_data"
    assert forecast["mean_php"] is forecast["lower_php"] is forecast["upper_php"] is None
    assert forecast["period_end"] == "2026-12-31"


def test_forecast_for_a_past_period_is_ignored(client, db, world):
    add_forecast(
        db, world.submeter_a, ForecastStatus.READY, Decimal(1), Decimal(1), Decimal(1),
        period_end=date(2026, 11, 30),
    )
    forecast = summary(client, "tenant.a@test.local", world.room_a).json()["forecast"]
    assert forecast["status"] == "insufficient_data"


def test_room_without_submeter(client, db):
    landlord = make_user(db, "solo@test.local", Role.LANDLORD)
    room = make_room(db, landlord.user_id, "C1", with_submeter=False)
    body = summary(client, "solo@test.local", room).json()
    assert body["reading_status"] == "none"
    assert body["forecast"]["status"] == "insufficient_data"


def test_same_day_replacement_cannot_read_former_tenant_captures(client, world, db):
    old = db.query(TenantAssignment).filter_by(room_id=world.room_a.room_id, end_date=None).order_by(
        TenantAssignment.start_date).first()
    old.revoked_at = NOW - timedelta(minutes=30)
    old.end_date = TODAY
    new = make_user(db, "new@test.local", Role.TENANT)
    db.add(TenantAssignment(tenant_id=new.user_id, room_id=old.room_id, start_date=TODAY))
    add_reading(db, world.submeter_a, "1234", NOW - timedelta(hours=1))
    headers = auth_header(client, new.email)
    url = f"/v1/units/{old.room_id}"
    assert client.get(url + "/summary", headers=headers).json()["cumulative_kwh"] is None
    assert not client.get(url + "/readings", headers=headers).json()["readings"]
    add_reading(db, world.submeter_a, "1235", NOW)
    assert len(client.get(url + "/readings", headers=headers).json()["readings"]) == 1
    assert client.get(url + "/summary", headers=headers).json()["consumption_today_kwh"] is None


def test_forecast_does_not_read_before_same_day_handoff(client, world, db):
    world.room_a.property.latitude = Decimal("10.720200")
    world.room_a.property.longitude = Decimal("122.562100")
    old = db.query(TenantAssignment).filter_by(
        room_id=world.room_a.room_id, tenant_id=world.tenant_a_id, end_date=None
    ).one()
    old.revoked_at = NOW - timedelta(minutes=30)
    old.end_date = TODAY
    new = make_user(db, "new-forecast@test.local", Role.TENANT)
    db.add(TenantAssignment(tenant_id=new.user_id, room_id=old.room_id, start_date=TODAY))
    db.add(
        Forecast(
            submeter_id=world.submeter_a.submeter_id,
            period_start=TODAY,
            period_end=date(2026, 12, 31),
            status=ForecastStatus.READY,
            generated_at=NOW,
            visibility_from=datetime(2026, 12, 4, 16, tzinfo=timezone.utc),
            consumption_to_date_kwh=Decimal("100"),
            projected_kwh=Decimal("150"),
            projected_total_lower_kwh=Decimal("140"),
            projected_total_upper_kwh=Decimal("160"),
            daily_average_baseline_remaining_kwh=Decimal("10"),
            daily_average_baseline_total_kwh=Decimal("110"),
        )
    )
    add_reading(db, world.submeter_a, "1234", NOW - timedelta(hours=1))
    db.commit()

    async def fake_forecast(**kwargs):
        raise AssertionError("Previous tenant readings reached the forecast model")

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "app.services.forecasting.unit_forecast.forecast_unit_consumption",
            fake_forecast,
        )
        response = client.post(
            f"/v1/units/{old.room_id}/forecast",
            headers=auth_header(client, new.email),
        )

    assert response.status_code == 200
    assert response.json()["status"] == "insufficient_data"


def test_landlord_ocr_history_preserves_extraction_and_scopes_pages(client, db, world):
    from app.models import AuditLog, User

    meter = world.submeter_a
    owner = auth_header(client, "landlord.a@test.local")
    url = f"/v1/properties/{world.room_a.property_id}/rooms/{world.room_a.room_id}/history?kind=ocr"
    old = MeterReading(submeter_id=meter.submeter_id, source=ReadingSource.FALLBACK_PHOTO,
                       captured_at=MIDNIGHT_UTC - timedelta(minutes=1), status=ReadingStatus.FLAGGED,
                       flag_reason="Unreadable")
    new = MeterReading(submeter_id=meter.submeter_id, source=ReadingSource.DEVICE,
                       captured_at=MIDNIGHT_UTC, status=ReadingStatus.ACCEPTED,
                       reading_kwh=Decimal("1002.5"), ocr_confidence=Decimal("57.30"))
    db.add_all([old, new, MeterReading(submeter_id=meter.submeter_id, source=ReadingSource.MANUAL,
                                      captured_at=NOW, reading_kwh=Decimal("1100"))])
    db.flush()
    admin = db.query(User).filter_by(role=Role.ADMIN).one()
    db.add(AuditLog(user_id=admin.user_id, entity_type="meter_reading", entity_id=new.reading_id,
                    action="reading.corrected", old_value={"reading_kwh": "1007.500"}))
    db.commit()
    page = client.get(url + "&limit=1", headers=owner).json()
    record, = page["records"]
    assert record["extracted_kwh"] == "1007.500" and Decimal(record["corrected_kwh"]) == Decimal("1002.500")
    assert record["confidence"] == "57.30" and record["source"] == "DEVICE"
    second = client.get(url + "&cursor=" + page["next_cursor"], headers=owner).json()
    assert second["next_cursor"] is None and second["records"][0]["flag_reason"] == "Unreadable"
    assert second["records"][0]["extracted_kwh"] is None
    assert client.get(url + "&through=2026-12-04", headers=owner).json() == second
    assert client.get(url, headers=auth_header(client, "landlord.b@test.local")).status_code == 404
    assert client.get(url, headers=auth_header(client, "tenant.a@test.local")).status_code == 403
    assert client.get(url.replace(str(world.room_a.room_id), str(world.room_b.room_id)), headers=owner).status_code == 404


def test_forecast_history_includes_old_periods_and_tied_timestamps(client, db, world):
    owner = auth_header(client, "landlord.a@test.local")
    url = f"/v1/properties/{world.room_a.property_id}/rooms/{world.room_a.room_id}/history?kind=forecasts&limit=1"
    assert client.get(url, headers=owner).json()["records"] == []
    for month, status in (
        (1, ForecastStatus.READY),
        (2, ForecastStatus.INSUFFICIENT_DATA),
    ):
        db.add(
            Forecast(
                submeter_id=world.submeter_a.submeter_id,
                period_start=date(2025, month, 1),
                period_end=date(2025, month, 28 if month == 2 else 31),
                generated_at=NOW,
                status=status,
                projected_cost_low=500 if status == ForecastStatus.READY else None,
                projected_cost_high=700 if status == ForecastStatus.READY else None,
            )
        )
    db.commit()
    first = client.get(url, headers=owner).json()
    second = client.get(url + "&cursor=" + first["next_cursor"], headers=owner).json()
    records = first["records"] + second["records"]
    assert {r["status"] for r in records} == {"READY", "INSUFFICIENT_DATA"}
    ready = next(r for r in records if r["status"] == "READY")
    assert ready["lower_php"] == "500.00" and ready["upper_php"] == "700.00"
    assert second["next_cursor"] is None


def test_storing_forecast_upserts_same_submeter_period(db, world):
    from app.services.forecasting.unit_forecast import store_forecast

    store_forecast(
        db,
        world.submeter_a.submeter_id,
        date(2026, 12, 1),
        date(2026, 12, 31),
        ForecastStatus.READY,
        consumption_to_date_kwh=Decimal("10"),
        projected_total_kwh=Decimal("20"),
    )
    store_forecast(
        db,
        world.submeter_a.submeter_id,
        date(2026, 12, 1),
        date(2026, 12, 31),
        ForecastStatus.INSUFFICIENT_DATA,
    )

    rows = db.query(Forecast).filter_by(
        submeter_id=world.submeter_a.submeter_id,
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    ).all()
    assert len(rows) == 1
    assert rows[0].status == ForecastStatus.INSUFFICIENT_DATA
    assert rows[0].consumption_to_date_kwh is None
    assert rows[0].projected_kwh is None


def test_unit_month_end_forecast(client, db, world, monkeypatch):
    world.room_a.property.latitude = Decimal("10.720200")
    world.room_a.property.longitude = Decimal("122.562100")
    db.commit()
    add_reading(db, world.submeter_a, "1100", datetime(2026, 11, 30, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1102", datetime(2026, 12, 1, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1105", datetime(2026, 12, 2, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1107", datetime(2026, 12, 3, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1120", NOW)  # today's partial use is not counted yet

    forecast_calls = 0

    async def fake_forecast(**kwargs):
        nonlocal forecast_calls
        forecast_calls += 1
        assert kwargs["future_start"] == "2026-12-05"
        assert kwargs["future_end"] == "2026-12-31"
        assert kwargs["readings"]["timestamp"].max() == datetime(2026, 12, 3, 2)
        return {
            "forecast": {
                "total_mean": 10,
                "total_lower": 9,
                "total_upper": 11,
            },
            "baseline_forecast": {
                "daily_mean": 2,
                "total_mean": 8,
            },
            "weather_fallback_days": 11,
        }

    monkeypatch.setattr(
        "app.services.forecasting.unit_forecast.forecast_unit_consumption",
        fake_forecast,
    )
    response = client.post(
        f"/v1/units/{world.room_a.room_id}/forecast",
        headers=auth_header(client, "tenant.a@test.local"),
    )
    cached_response = client.post(
        f"/v1/units/{world.room_a.room_id}/forecast",
        headers=auth_header(client, "tenant.a@test.local"),
    )

    assert response.status_code == 200
    assert cached_response.json() == response.json()
    assert forecast_calls == 1
    assert response.json() == {
        "status": "ready",
        "period_start": "2026-12-01",
        "period_end": "2026-12-31",
        "consumption_to_date_kwh": "7.000",
        "projected_remaining_kwh": "10.000",
        "projected_total_kwh": "17.000",
        "projected_total_lower_kwh": "16.000",
        "projected_total_upper_kwh": "18.000",
        "daily_average_baseline_remaining_kwh": "8.000",
        "daily_average_baseline_total_kwh": "15.000",
        "weather_fallback_days": 11,
    }


def test_concurrent_forecasts_share_one_model_run(db, world, monkeypatch):
    from app.routers.units import unit_forecast

    world.room_a.property.latitude = Decimal("10.720200")
    world.room_a.property.longitude = Decimal("122.562100")
    add_reading(db, world.submeter_a, "1100", datetime(2026, 12, 2, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1102", datetime(2026, 12, 3, 2, tzinfo=timezone.utc))
    tenant = db.query(User).filter_by(email="tenant.a@test.local").one()
    forecast_calls = 0

    async def fake_forecast(**_kwargs):
        nonlocal forecast_calls
        forecast_calls += 1
        await asyncio.sleep(0.01)
        return {
            "forecast": {"total_mean": 10, "total_lower": 9, "total_upper": 11},
            "baseline_forecast": {"total_mean": 8},
            "weather_fallback_days": 0,
        }

    monkeypatch.setattr(
        "app.services.forecasting.unit_forecast.forecast_unit_consumption",
        fake_forecast,
    )

    async def concurrent_requests():
        return await asyncio.gather(
            unit_forecast(world.room_a.room_id, tenant, db, NOW),
            unit_forecast(world.room_a.room_id, tenant, db, NOW),
        )

    first, second = asyncio.run(concurrent_requests())
    assert first == second
    assert forecast_calls == 1


def test_unit_forecast_evaluation_reports_both_methods_for_admin(client, db, world, monkeypatch):
    world.room_a.property.latitude = Decimal("10.720200")
    world.room_a.property.longitude = Decimal("122.562100")
    db.commit()
    add_reading(db, world.submeter_a, "1100", datetime(2026, 11, 30, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1102", datetime(2026, 12, 1, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1105", datetime(2026, 12, 2, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1107", datetime(2026, 12, 3, 2, tzinfo=timezone.utc))
    add_reading(db, world.submeter_a, "1120", NOW)

    async def fake_evaluation(readings, latitude, longitude):
        assert latitude == 10.7202
        assert longitude == 122.5621
        assert readings["timestamp"].max() == datetime(2026, 12, 3, 2)
        return {
            "training_days": 20,
            "test_days": 5,
            "test_start": "2026-11-29",
            "test_end": "2026-12-03",
            "model_mae": 1.25,
            "model_rmse": 1.5,
            "baseline_mae": 2.25,
            "baseline_rmse": 2.5,
            "wilcoxon_statistic": 1.0,
            "wilcoxon_p_value": 0.04,
            "significant_at_alpha": True,
            "paired_days": 5,
            "nonzero_error_differences": 5,
            "median_model_minus_baseline_absolute_error": -1.0,
        }

    monkeypatch.setattr("app.routers.units.evaluate_historical_readings", fake_evaluation)
    response = client.post(
        f"/v1/units/{world.room_a.room_id}/evaluate-forecast",
        headers=auth_header(client, "admin@test.local"),
    )

    assert response.status_code == 200
    assert response.json() == {
        "training_days": 20,
        "test_days": 5,
        "test_start": "2026-11-29",
        "test_end": "2026-12-03",
        "model_mae_kwh": 1.25,
        "model_rmse_kwh": 1.5,
        "baseline_mae_kwh": 2.25,
        "baseline_rmse_kwh": 2.5,
        "wilcoxon_statistic": 1.0,
        "wilcoxon_p_value": 0.04,
        "alpha": 0.05,
        "significant_at_alpha": True,
        "paired_days": 5,
        "nonzero_error_differences": 5,
        "median_model_minus_baseline_absolute_error_kwh": -1.0,
    }


@pytest.mark.parametrize("email", ["tenant.a@test.local", "landlord.a@test.local"])
def test_unit_forecast_evaluation_is_admin_only(client, world, email):
    response = client.post(
        f"/v1/units/{world.room_a.room_id}/evaluate-forecast",
        headers=auth_header(client, email),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Forbidden"


def test_unit_forecast_requires_authorized_unit(client, world):
    response = client.post(
        f"/v1/units/{world.room_b.room_id}/forecast",
        headers=auth_header(client, "tenant.a@test.local"),
    )
    assert response.status_code == 404


def test_unit_forecast_without_coordinates_is_insufficient(client, world):
    response = client.post(
        f"/v1/units/{world.room_a.room_id}/forecast",
        headers=auth_header(client, "tenant.a@test.local"),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "insufficient_data"
    assert response.json()["projected_total_kwh"] is None
