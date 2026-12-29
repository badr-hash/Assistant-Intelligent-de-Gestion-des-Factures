from __future__ import annotations

import os

from app.core.config import BASE_DIR


MODEL_REGISTRY_NAME = "InvoiceFlowOCRQuality"


def get_mlflow_tracking_uri() -> str:
    return os.getenv("MLFLOW_TRACKING_URI", f"sqlite:///{BASE_DIR / 'mlflow.db'}")
