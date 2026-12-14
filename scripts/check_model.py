from pathlib import Path

# Backend root directory
ROOT = Path(__file__).resolve().parents[1]

WEIGHTS = (
    ROOT
    / "trained-models"
    / "meter-displays"
    / "rf-detr-small"
    / "weights.pt"
)

print("Weights exist:", WEIGHTS.exists())
print("Weights path:", WEIGHTS)

if WEIGHTS.exists():
    print(
        "File size:",
        round(WEIGHTS.stat().st_size / (1024 * 1024), 2),
        "MB"
    )
else:
    print("Please check whether weights.pt is in the expected directory.")