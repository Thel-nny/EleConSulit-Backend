"""Give a demo room a new join code and save it as a QR image (development only).

Prints the code, saves dev-room-qr.png, and draws the QR in the terminal.
Usage: python -m app.devtools.make_room_qr [--room "Room 1"] [--property "Demo Boarding House"]
"""

import argparse
import sys

from sqlalchemy import select

from app.core.clock import get_now
from app.core.config import settings
from app.db import SessionLocal
from app.devtools.seed import DEMO_PROPERTY
from app.models import Property, Room
from app.services.joining import set_join_code

PNG_PATH = "dev-room-qr.png"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--room", default="Room 1", help='room name (default: "Room 1")')
    parser.add_argument("--property", default=DEMO_PROPERTY, help="property name")
    args = parser.parse_args()

    if settings.environment != "development":
        sys.exit("Refusing to run: ENVIRONMENT is not 'development'. Landlords make real codes in the app.")

    with SessionLocal() as db:
        room = db.scalar(
            select(Room)
            .join(Property, Property.property_id == Room.property_id)
            .where(Room.name == args.room, Property.name == args.property)
        )
        if room is None:
            sys.exit(f'No room "{args.room}" in "{args.property}". Run python -m app.devtools.seed first.')
        out = set_join_code(room, get_now())
        db.commit()

    print(f"\n  {out.room_name} at {out.property_name}")
    print(f"  Code (type it in the app): {out.code}")
    print(f"  QR contains:               {out.qr_payload}\n")

    try:
        import qrcode
    except ImportError:
        print('  No QR image: run  pip install "qrcode[pil]"  and run this again.')
        return

    qr = qrcode.QRCode(border=2)
    qr.add_data(out.qr_payload)
    qr.make(fit=True)
    try:
        qr.make_image().save(PNG_PATH)
        print(f"  Saved {PNG_PATH}: open it full screen and scan it with the app.\n")
    except ImportError:
        print('  PNG not saved: Pillow is missing. Run  pip install "qrcode[pil]".\n')
    try:
        qr.print_ascii(invert=True)  # also scannable straight from a dark terminal
    except UnicodeEncodeError:
        pass  # older Windows consoles cannot draw the blocks; the PNG is enough


if __name__ == "__main__":
    main()
