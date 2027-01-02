from datetime import datetime
from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, Field

# Sent by the ESP32. Every field is optional: leave out what the device cannot measure.


class HeartbeatIn(BaseModel):
    reported_at: AwareDatetime | None = None  # the device's own clock
    battery_pct: int | None = Field(default=None, ge=0, le=100)
    board_temp_c: Decimal | None = Field(default=None, ge=-40, le=125, max_digits=4, decimal_places=1)
    wifi_rssi: int | None = Field(default=None, ge=-127, le=0)
    firmware_version: str | None = Field(default=None, max_length=20)
