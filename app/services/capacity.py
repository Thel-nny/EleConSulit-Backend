from datetime import datetime

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Property, Room, User
from app.models.property import CapacitySubscription as Subscription


class Capacity(BaseModel):
    used: int
    limit: int
    pending: bool


def capacity(db: Session, owner: User, prop: Property | None, now: datetime, *, lock=False) -> Capacity:
    # Serialize counting and creation on the same owner row, even for the first property.
    if lock:
        db.scalar(select(User.user_id).where(User.user_id == owner.user_id).with_for_update())
    target = prop.property_id if prop else None
    count = (select(func.count(Room.room_id)).where(Room.property_id == target) if prop else
             select(func.count(Property.property_id)).where(Property.landlord_id == owner.user_id))
    extras = select(Subscription).where(
        Subscription.landlord_id == owner.user_id, Subscription.property_id == target
    )
    active = db.scalar(select(func.count()).select_from(extras.where(Subscription.expires_at > now).subquery()))
    pending = db.scalar(extras.where(Subscription.decided_by.is_(None)))
    return Capacity(used=db.scalar(count), limit=(5 if prop else 1) + active, pending=pending is not None)


def check_capacity(db: Session, owner: User, prop: Property | None, now: datetime) -> None:
    slots = capacity(db, owner, prop, now, lock=True)
    if slots.used >= slots.limit:
        item = "room" if prop else "property"
        raise HTTPException(403, f"An additional {item} subscription is required.")
