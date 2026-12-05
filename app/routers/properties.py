from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from app.core.deps import DbSession, require_role
from app.models import Property, Role, Room, User
from app.schemas.units import PropertyOut

router = APIRouter(prefix="/v1/properties", tags=["properties"])

LandlordUser = Annotated[User, Depends(require_role(Role.LANDLORD))]


@router.get("", response_model=list[PropertyOut])
def my_properties(user: LandlordUser, db: DbSession) -> list[PropertyOut]:
    """Landlord-only. Tenants and admins get 403. Returns only the caller's properties."""
    rows = db.execute(
        select(Property, func.count(Room.room_id))
        .outerjoin(Room, Room.property_id == Property.property_id)
        .where(Property.landlord_id == user.user_id)
        .group_by(Property.property_id)
        .order_by(Property.name)
    ).all()
    return [
        PropertyOut(id=p.property_id, name=p.name, address=p.address, room_count=count)
        for p, count in rows
    ]
