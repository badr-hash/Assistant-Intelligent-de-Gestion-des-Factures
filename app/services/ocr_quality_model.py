from __future__ import annotations

from pathlib import Path

import joblib


MODEL_PATH = Path(__file__).resolve().parents[2] / "artifacts" / "ocr_quality.joblib"


class OCRQualityModel:
    def __init__(self, model_path: Path = MODEL_PATH) -> None:
        self.model_path = model_path
        self.pipeline = None
        self.model_version = "unavailable"
        self.baseline: dict[str, dict[str, float]] | None = None
        if model_path.exists():
            saved_model = joblib.load(model_path)
            if isinstance(saved_model, dict) and "model" in saved_model:
                self.pipeline = saved_model["model"]
                self.model_version = str(saved_model.get("version", "unregistered"))
                self.baseline = saved_model.get("baseline")
            else:
                self.pipeline = saved_model
                self.model_version = "unregistered"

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
