"""Landlord history for one owned submeter, newest first."""
import uuid
from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.models import AuditLog, Forecast, MeterReading, ReadingSource
from app.schemas.units import ForecastRecord, MeterHistory, OcrRecord
from app.services.summary import manila_day_start_of


def meter_history(db: Session, meter_id: uuid.UUID, kind: str, through: date | None,
                  cursor: uuid.UUID | None, limit: int) -> MeterHistory:
    if kind == "ocr":
        stamp, key = MeterReading.captured_at, MeterReading.reading_id
        query = select(MeterReading).where(
            MeterReading.submeter_id == meter_id,
            MeterReading.source.in_([ReadingSource.DEVICE, ReadingSource.FALLBACK_PHOTO]),
        )
    else:
        stamp, key = Forecast.generated_at, Forecast.forecast_id
        query = select(Forecast).where(Forecast.submeter_id == meter_id)

    if through and through < date.max:
        query = query.where(stamp < manila_day_start_of(through + timedelta(days=1)))
    # The UUID breaks ties for forecasts generated in the same batch.
    if cursor:
        anchor = db.scalar(query.with_only_columns(stamp).where(key == cursor))
        if anchor is None:
            raise HTTPException(404, "History page no longer available")
        query = query.where(tuple_(stamp, key) < tuple_(anchor, cursor))
    rows = list(db.scalars(query.order_by(stamp.desc(), key.desc()).limit(limit + 1)))
    if kind == "ocr":
        records = _ocr_records(db, rows[:limit])
    else:
        records = [
            ForecastRecord(
                id=row.forecast_id, generated_at=as_utc(row.generated_at),
                period_start=row.period_start, period_end=row.period_end, status=row.status.value,
                consumption_to_date_kwh=row.consumption_to_date_kwh, projected_kwh=row.projected_kwh,
                lower_php=row.projected_cost_low, upper_php=row.projected_cost_high,
            )
            for row in rows[:limit]
        ]
    return MeterHistory(records=records, next_cursor=records[-1].id if len(rows) > limit else None)


def _ocr_records(db: Session, rows: list[MeterReading]) -> list[OcrRecord]:
    # Review overwrites the meter value. Recover the original extraction without
    # exposing administrator details or other audit data.
    originals = {}
    for log in db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "meter_reading", AuditLog.action == "reading.corrected",
        AuditLog.entity_id.in_([row.reading_id for row in rows]),
    ).order_by(AuditLog.created_at)):
        originals.setdefault(log.entity_id, (log.old_value or {}).get("reading_kwh"))
    return [
        OcrRecord(
            id=row.reading_id, captured_at=as_utc(row.captured_at), status=row.status.value,
            source=row.source.value, confidence=row.ocr_confidence, flag_reason=row.flag_reason,
            extracted_kwh=originals.get(row.reading_id, row.reading_kwh),
            corrected_kwh=row.reading_kwh if row.reading_id in originals else None,
        )
        for row in rows
    ]
