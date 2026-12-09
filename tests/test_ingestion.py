"""CAP-80: the device upload contract in app/services/ingestion.py.

Concurrent duplicate uploads need real row locks, so that case is in
test_postgres_schema.py.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import MeterReading, ReadingSource, ReadingStatus, Role
from app.services.ingestion import (
    FRESHNESS,
    DeviceUpload,
    IngestError,
    record_device_reading,
    sha256_hex,
    verify_image,
)
from tests.conftest import make_user
from tests.factories import make_device, make_room

NOW = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)
KEY = "device-secret-key"
IMAGE = b"\xff\xd8\xff fake jpeg bytes"
DIGEST = sha256_hex(IMAGE)


@pytest.fixture
def device(db):
    landlord = make_user(db, "landlord@test.local", Role.LANDLORD)
    room = make_room(db, landlord)
    device = make_device(db, room.submeter, key=KEY)
    db.commit()
    return device


def upload(**overrides) -> DeviceUpload:
    values = dict(
        device_key=KEY, nonce=1, captured_at=NOW, image_sha256=DIGEST, image_path="readings/1.jpg"
    )
    values.update(overrides)
    return DeviceUpload(**values)


def ingest(db, up: DeviceUpload, now: datetime = NOW):
    result = record_device_reading(db, up, now)
    db.commit()
    return result


def count_readings(db) -> int:
    return db.scalar(select(func.count()).select_from(MeterReading))


def refused(db, up: DeviceUpload, status: int, now: datetime = NOW) -> IngestError:
    with pytest.raises(IngestError) as caught:
        record_device_reading(db, up, now)
    db.rollback()
    assert caught.value.status_code == status
    return caught.value


# ---------------------------------------------------------------- happy path


def test_upload_is_stored_pending_without_kwh(db, device):
    result = ingest(db, upload())
    assert result.created
    r = result.reading
    assert (r.status, r.reading_kwh, r.source) == (ReadingStatus.PENDING, None, ReadingSource.DEVICE)
    assert (r.device_id, r.submeter_id, r.nonce, r.image_sha256) == (
        device.device_id, device.submeter_id, 1, DIGEST,
    )
    db.refresh(device)
    assert device.last_nonce == 1
    assert device.last_seen_at is not None


def test_identical_retry_returns_the_same_reading(db, device):
    first = ingest(db, upload())
    again = ingest(db, upload())  # e.g. the device never got the first reply
    assert not again.created
    assert again.reading.reading_id == first.reading.reading_id
    assert count_readings(db) == 1


def test_next_nonce_is_accepted(db, device):
    ingest(db, upload(nonce=1))
    ingest(db, upload(nonce=2, captured_at=NOW + timedelta(minutes=1), image_path="readings/2.jpg"))
    assert count_readings(db) == 2


# ---------------------------------------------------------------- replay and tampering


def test_same_nonce_with_different_image_is_refused(db, device):
    ingest(db, upload())
    refused(db, upload(image_sha256=sha256_hex(b"other image")), 409)
    assert count_readings(db) == 1


def test_same_nonce_with_different_time_is_refused(db, device):
    ingest(db, upload())
    refused(db, upload(captured_at=NOW + timedelta(seconds=30)), 409)


def test_older_nonce_is_refused(db, device):
    ingest(db, upload(nonce=5))
    refused(db, upload(nonce=4, captured_at=NOW + timedelta(minutes=1)), 409)


@pytest.mark.parametrize("offset", [FRESHNESS + timedelta(seconds=1), -FRESHNESS - timedelta(seconds=1)])
def test_capture_time_far_from_server_time_is_refused(db, device, offset):
    refused(db, upload(captured_at=NOW + offset), 400)


def test_capture_time_at_the_freshness_limit_is_accepted(db, device):
    assert ingest(db, upload(captured_at=NOW - FRESHNESS)).created


# ---------------------------------------------------------------- device identity


def test_unknown_key_is_refused(db, device):
    refused(db, upload(device_key="wrong-key"), 401)


def test_revoked_key_is_refused(db, device):
    device.key_revoked_at = NOW - timedelta(days=1)
    db.commit()
    refused(db, upload(), 401)


def test_unpaired_device_is_refused(db, device):
    device.submeter_id = None
    db.commit()
    refused(db, upload(), 409)


# ---------------------------------------------------------------- input format


@pytest.mark.parametrize("digest", ["abc", DIGEST.upper(), "g" * 64])
def test_bad_digest_format_is_refused(db, device, digest):
    refused(db, upload(image_sha256=digest), 400)


def test_non_positive_nonce_is_refused(db, device):
    refused(db, upload(nonce=0), 400)


def test_image_bytes_must_match_the_declared_digest():
    verify_image(IMAGE, DIGEST)
    with pytest.raises(IngestError) as caught:
        verify_image(IMAGE + b"tampered", DIGEST)
    assert caught.value.status_code == 400


# ---------------------------------------------------------------- failure does not burn the nonce


def test_failed_transaction_does_not_use_up_the_nonce(db, device):
    ingest(db, upload(nonce=1))

    # nonce 2 fails on insert: a reading for this submeter at this time already exists.
    with pytest.raises(IntegrityError):
        record_device_reading(db, upload(nonce=2, image_path="readings/2.jpg"), NOW)
    db.rollback()
    db.refresh(device)
    assert device.last_nonce == 1

    # The device retries nonce 2 with a new capture, and it goes through.
    later = NOW + timedelta(minutes=1)
    assert ingest(db, upload(nonce=2, captured_at=later, image_path="readings/2.jpg"), now=later).created
