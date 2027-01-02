
import os
from pathlib import Path

from huggingface_hub import hf_hub_download


ROOT = Path(__file__).resolve().parents[1]

MODEL_DIR = (
    ROOT
    / "trained-models"
    / "meter-displays"
    / "rf-detr-small"
)

MODEL_PATH = MODEL_DIR / "rf-detr-small.pth"

REPO_ID = os.environ.get("MODEL_REPO_ID")
HF_TOKEN = os.environ.get("HF_TOKEN")


def download_model():
    if MODEL_PATH.is_file() and MODEL_PATH.stat().st_size > 0:
        print("RF-DETR weights already exist.")
        return

    if not REPO_ID:
        raise RuntimeError("MODEL_REPO_ID is not configured.")

    if not HF_TOKEN:
        raise RuntimeError("HF_TOKEN is not configured.")

    MODEL_DIR.mkdir(parents=True, exist_ok=True)

    print("Downloading RF-DETR weights from Hugging Face...")

    downloaded_path = hf_hub_download(
        repo_id=REPO_ID,
        filename="rf-detr-small.pth",
        repo_type="model",
        token=HF_TOKEN,
        local_dir=str(MODEL_DIR),
    )

    print(f"Model downloaded successfully: {downloaded_path}")


if __name__ == "__main__":
    download_model()
