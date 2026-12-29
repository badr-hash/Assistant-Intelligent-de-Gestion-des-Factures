from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from app.services.ocr_quality_model import OCRQualityModel
from app.services.model_quality import build_quality_report
from scripts.train_ocr_quality import FEATURE_COLUMNS, split_training_data


def test_missing_model_fails_explicitly() -> None:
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
