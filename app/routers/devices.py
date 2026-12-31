from typing import Annotated

from fastapi import APIRouter, Header, Response, status

from app.core.clock import Now
from app.core.deps import DbSession
from app.schemas.devices import HeartbeatIn
from app.services import device_health

# Called by the cameras, not by people: authenticated with the device key, not a login.
router = APIRouter(prefix="/v1/device", tags=["device"])


@router.post("/heartbeat", status_code=status.HTTP_204_NO_CONTENT)
def heartbeat(
    body: HeartbeatIn,
    db: DbSession,
    now: Now,
    device_key: Annotated[str | None, Header(alias="X-Device-Key", max_length=200)] = None,
) -> Response:
    device = device_health.authenticate_device(db, device_key)
    device_health.record_heartbeat(db, device, body, now)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
