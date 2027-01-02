from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.core.clock import Now
from app.core.deps import DbSession
from app.models import Device
from app.schemas.devices import HeartbeatIn
from app.services import device_health

# Called by the cameras, not by people: authenticated with the device key, not a login.
router = APIRouter(prefix="/v1/device", tags=["device"])


def _device(
    db: DbSession,
    device_key: Annotated[str | None, Header(alias="X-Device-Key", max_length=200)] = None,
) -> Device:
    return device_health.authenticate_device(db, device_key)


async def _heartbeat_body(request: Request, _auth: Annotated[Device, Depends(_device)]) -> HeartbeatIn:
    # Parsed only after the key is checked, so callers without a key get 401, not validation details.
    try:
        return HeartbeatIn.model_validate_json(await request.body())
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False)) from exc


@router.post(
    "/heartbeat",
    status_code=status.HTTP_204_NO_CONTENT,
    openapi_extra={"requestBody": {"content": {"application/json": {"schema": HeartbeatIn.model_json_schema()}}}},
)
def heartbeat(
    device: Annotated[Device, Depends(_device)],
    body: Annotated[HeartbeatIn, Depends(_heartbeat_body)],
    db: DbSession,
    now: Now,
) -> Response:
    device_health.record_heartbeat(db, device, body, now)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
