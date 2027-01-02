import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.core.config import settings
from app.db import get_db
from app.routers import admin, auth, bills, devices, invites, ocr, properties, subscriptions, units
from app.services.landlord_billing import overdue

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Warn at startup if sign-up and password-reset codes can't reach users.
    for problem in settings.delivery_problems():
        logger.warning("Code delivery: %s", problem)
    if settings.billing_overdue_offset_days is None:
        yield
        return
    scheduler = AsyncIOScheduler(timezone="Asia/Manila")
    scheduler.add_job(overdue.daily_transition, "cron", hour=0, minute=0)
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.include_router(auth.router)
app.include_router(properties.router)
app.include_router(subscriptions.router)
app.include_router(units.router)
app.include_router(admin.router)
app.include_router(invites.router)
app.include_router(bills.router)
app.include_router(devices.router)
app.include_router(ocr.router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/db")
def health_db(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"database": "ok"}

