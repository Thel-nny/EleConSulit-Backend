import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import select

from app.core.clock import Now
from app.core.deps import DbSession, require_role
from app.models import Property, Role, User
from app.models.property import CapacitySubscription as Subscription
from app.services.capacity import Capacity, capacity
from app.services.properties import get_property_for_landlord

router = APIRouter(prefix="/v1", tags=["subscriptions"])
Owner = Annotated[User, Depends(require_role(Role.LANDLORD))]
Admin = Annotated[User, Depends(require_role(Role.ADMIN))]


@router.get("/capacity")
def available(user: Owner, db: DbSession, now: Now, property_id: uuid.UUID | None = None) -> Capacity:
    prop = get_property_for_landlord(db, user, property_id) if property_id else None
    return capacity(db, user, prop, now)


@router.post("/subscriptions")
def request_slot(user: Owner, db: DbSession, now: Now, property_id: uuid.UUID | None = None) -> Capacity:
    prop = get_property_for_landlord(db, user, property_id) if property_id else None
    slots = capacity(db, user, prop, now, lock=True)
    if slots.used < slots.limit:
        raise HTTPException(409, "You still have space on your plan")
    if not slots.pending:
        db.add(Subscription(landlord_id=user.user_id, property_id=property_id, requested_at=now))
        db.commit()
        slots.pending = True
    return slots


@router.get("/admin/subscriptions")
def pending_requests(user: Admin, db: DbSession):
    rows = db.execute(select(Subscription, User.email, Property.name)
                      .join(User, User.user_id == Subscription.landlord_id)
                      .outerjoin(Property, Property.property_id == Subscription.property_id)
                      .where(Subscription.decided_by.is_(None)).order_by(Subscription.requested_at))
    return [dict(id=s.id, landlord=email, property_name=name, requested_at=s.requested_at)
            for s, email, name in rows]


class Decision(BaseModel):
    # Explicit null declines the request.
    expires_at: AwareDatetime | None


@router.put("/admin/subscriptions/{request_id}")
def decide(request_id: uuid.UUID, body: Decision, user: Admin, db: DbSession, now: Now):
    slot = db.scalar(select(Subscription).where(Subscription.id == request_id).with_for_update())
    if not slot:
        raise HTTPException(404, "Subscription request not found")
    if slot.decided_by is not None:
        raise HTTPException(409, "Request already decided")
    if body.expires_at is not None and body.expires_at <= now:
        raise HTTPException(422, "Choose a future expiration date")
    slot.decided_by = user.user_id
    slot.expires_at = body.expires_at
    db.commit()
    return {"id": slot.id, "expires_at": slot.expires_at}
