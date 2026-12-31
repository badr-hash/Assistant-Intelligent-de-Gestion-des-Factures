from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from app.services.ocr_quality_model import OCRQualityModel
from app.services.model_quality import build_quality_report
from scripts.train_ocr_quality import FEATURE_COLUMNS, split_training_data


def test_missing_model_fails_explicitly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    model = OCRQualityModel(model_path=Path("missing.joblib"))
    with pytest.raises(RuntimeError, match="OCR quality model is unavailable"):
        model.predict(
            {
                "text_char_count": 1000,
                "word_count": 100,
                "numeric_token_count": 20,
                "field_hit_count": 7,
                "line_count": 30,
            }
        )


def test_ocr_model_loads_production_alias_and_baseline_from_mlflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.ocr_quality_model as model_module

    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        '{"features":{"word_count":{"mean":12.0,"std":2.0}}}',
        encoding="utf-8",
    )
    expected_pipeline = object()

    class _Version:
        version = "7"
        run_id = "run-7"

    class _Client:
        def __init__(self, *, tracking_uri: str):
            assert tracking_uri == "http://mlflow:5000"

        @staticmethod
        def get_model_version_by_alias(name: str, alias: str) -> _Version:
            assert name == "InvoiceFlowOCRQuality"
            assert alias == "production"
            return _Version()

        @staticmethod
        def download_artifacts(run_id: str, artifact_path: str) -> str:
            assert run_id == "run-7"
            assert artifact_path == "ocr_quality_candidate_baseline.json"
            return str(baseline_path)

    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
    monkeypatch.setattr(model_module, "MlflowClient", _Client)
    monkeypatch.setattr(model_module.mlflow.sklearn, "load_model", lambda uri: expected_pipeline)

    model = OCRQualityModel(model_path=tmp_path / "fallback.joblib")

    assert model.pipeline is expected_pipeline
    assert model.model_version == "7"
    assert model.baseline == {"word_count": {"mean": 12.0, "std": 2.0}}


def test_training_data_is_split_into_train_validation_and_test() -> None:
    rows = []
    for label in (0, 1):
        for sample in range(20):
            rows.append(
                {
                    **{
                        feature: sample % 11 if feature == "field_hit_count" else sample + label * 100
                        for feature in FEATURE_COLUMNS
                    },
                    "extractable": label,
                    "image": f"{label}-{sample}.jpg",
                }
            )
    frame = pd.DataFrame(rows)

    train, validation, test = split_training_data(frame)

    assert len(train) + len(validation) + len(test) == len(frame)
    assert round(len(train) / len(frame), 1) == 0.7
    assert all(split["extractable"].nunique() == 2 for split in (train, validation, test))
    assert set(train["image"]).isdisjoint(validation["image"])
    assert set(train["image"]).isdisjoint(test["image"])
    assert set(validation["image"]).isdisjoint(test["image"])


def test_training_data_rejects_missing_values() -> None:
    frame = pd.DataFrame(
        [
            {
                **{feature: 1 for feature in FEATURE_COLUMNS},
                "extractable": label,
                "image": f"{label}-{sample}.jpg",
            }
            for label in (0, 1)
            for sample in range(3)
        ]
    )
    frame.loc[0, "word_count"] = None

    with pytest.raises(ValueError, match="missing feature"):
        split_training_data(frame)


def test_quality_report_uses_current_model_labels_and_detects_drift(tmp_path: Path) -> None:
    baseline = {feature: {"mean": 10.0, "std": 1.0} for feature in FEATURE_COLUMNS}
    current_features = {feature: 14 for feature in FEATURE_COLUMNS}
    predictions = [
        {
            "features": current_features,
            "prediction": "extractable",
            "model_version": "v2",
            "actual_label": "needs_review",
        },
        {
            "features": current_features,
            "prediction": "extractable",
            "model_version": "v1",
            "actual_label": "extractable",
        },
    ]

    report = build_quality_report(predictions, baseline, "v2")

    assert report["labeled_prediction_count"] == 1
    assert report["metrics"]["accuracy"] == 0.0
    assert report["feature_drift"]["text_char_count"]["drift_detected"] is True
