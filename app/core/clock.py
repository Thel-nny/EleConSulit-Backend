from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends

# The Philippines has no daylight saving time, so a fixed UTC+8 offset is exact.
# The database and API always use UTC; Manila time is only used to decide
# "today" (midnight-to-midnight local) for consumption and tenancy dates.
MANILA = timezone(timedelta(hours=8), "Asia/Manila")


def get_now() -> datetime:
    """Current time in UTC. A dependency, so tests can freeze the clock."""
    return datetime.now(timezone.utc)


Now = Annotated[datetime, Depends(get_now)]


def as_utc(value: datetime) -> datetime:
    """Treat naive datetimes (SQLite in tests) as UTC; convert aware ones to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def manila_today(now: datetime) -> date:
    return as_utc(now).astimezone(MANILA).date()


def manila_day_start(now: datetime) -> datetime:
    """Midnight today in Manila, expressed in UTC."""
    start = datetime.combine(manila_today(now), datetime.min.time(), MANILA)
    return start.astimezone(timezone.utc)
