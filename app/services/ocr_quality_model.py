from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import joblib
import mlflow.sklearn
from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient

from app.core.mlflow_config import MODEL_REGISTRY_NAME

MODEL_PATH = Path(__file__).resolve().parents[2] / "artifacts" / "ocr_quality.joblib"
logger = logging.getLogger(__name__)


class OCRQualityModel:
    def __init__(self, model_path: Path = MODEL_PATH) -> None:
        self.model_path = model_path
        self.pipeline = None
        self.model_version = "unavailable"
        self.baseline: dict[str, dict[str, float]] | None = None
        self._load_registered_model()
        if self.pipeline is not None:
            return
        if model_path.exists():
            saved_model = joblib.load(model_path)
            if isinstance(saved_model, dict) and "model" in saved_model:
                self.pipeline = saved_model["model"]
                self.model_version = str(saved_model.get("version", "unregistered"))
                self.baseline = saved_model.get("baseline")
            else:
                self.pipeline = saved_model
                self.model_version = "unregistered"

    def _load_registered_model(self) -> None:
        tracking_uri = os.getenv("MLFLOW_TRACKING_URI")
        if not tracking_uri:
            return
        try:
            client = MlflowClient(tracking_uri=tracking_uri)
            version = client.get_model_version_by_alias(MODEL_REGISTRY_NAME, "production")
            model = mlflow.sklearn.load_model(f"models:/{MODEL_REGISTRY_NAME}@production")
            baseline_path = client.download_artifacts(
                version.run_id,
                "ocr_quality_candidate_baseline.json",
            )
            baseline = json.loads(Path(baseline_path).read_text(encoding="utf-8"))["features"]
        except (MlflowException, OSError, ValueError, KeyError) as exc:
            logger.warning("Could not load the production OCR model from MLflow: %s", exc)
            return
        self.pipeline = model
        self.model_version = str(version.version)
        self.baseline = baseline

    def predict(self, features: dict[str, int]) -> tuple[str, float]:
        if self.pipeline is None:
            raise RuntimeError(f"OCR quality model is unavailable at {self.model_path}.")

        columns = [
            "text_char_count",
            "word_count",
            "numeric_token_count",
            "field_hit_count",
            "line_count",
        ]
        import pandas as pd

        frame = pd.DataFrame([[features[column] for column in columns]], columns=columns)
        classes = list(getattr(self.pipeline, "classes_", []))
        if 1 in classes:
            positive_index = classes.index(1)
            probability = float(self.pipeline.predict_proba(frame)[0][positive_index])
        else:
            probability = 0.0
        prediction = "extractable" if probability >= 0.5 else "needs_review"
        return prediction, round(probability, 4)
