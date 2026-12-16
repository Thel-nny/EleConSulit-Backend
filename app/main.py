from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.core.config import settings
from app.db import get_db
from app.routers import admin, auth, properties, units

app = FastAPI(title=settings.app_name)

app.include_router(auth.router)
app.include_router(properties.router)
app.include_router(units.router)
app.include_router(admin.router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/db")
def health_db(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"database": "ok"}

