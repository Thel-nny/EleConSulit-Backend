
from pathlib import Path
from rfdetr import RFDETRSmall

ROOT = Path(__file__).resolve().parents[1]

WEIGHTS = (
    ROOT
    / "trained-models"
    / "meter-displays"
    / "rf-detr-small"
    / "rf-detr-small.pth"
)

print("Loading RF-DETR Small checkpoint...")
print("Checkpoint:", WEIGHTS)

model = RFDETRSmall.from_checkpoint(
    str(WEIGHTS),
    device="cpu"
)

print("\nModel loaded successfully!")
print("Model type:", type(model).__name__)
