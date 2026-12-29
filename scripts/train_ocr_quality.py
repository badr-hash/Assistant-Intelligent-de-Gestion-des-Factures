from __future__ import annotations

import json
from pathlib import Path
import sys

import joblib
import mlflow
import mlflow.sklearn
import numpy as np
import pandas as pd
from huggingface_hub import snapshot_download
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, precision_score, recall_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.mlflow_config import MODEL_REGISTRY_NAME, get_mlflow_tracking_uri
from app.services.pdf_parser import InvoiceParserService


FEATURE_COLUMNS = [
    "text_char_count",
    "word_count",
    "numeric_token_count",
    "field_hit_count",
    "line_count",
]


def download_dataset(output_dir: Path, max_samples: int) -> list[Path]:
    snapshot_dir = Path(
        snapshot_download(
            repo_id="Voxel51/scanned_receipts",
            repo_type="dataset",
            allow_patterns=["data/*.jpg"],
            local_dir=str(output_dir),
        )
    )
    images = sorted(snapshot_dir.glob("data/*.jpg"))
    return images[:max_samples] if max_samples > 0 else images


def build_feature_row(image_path: Path, parser: InvoiceParserService) -> dict[str, int | str] | None:
    import pytesseract
    from PIL import Image

    text = pytesseract.image_to_string(Image.open(image_path))

    parsed = parser.parse_text(text)
    field_values = [
        parsed.vendor_name,
        parsed.invoice_number,
        parsed.invoice_date,
        parsed.due_date,
        parsed.currency,
        parsed.net_amount,
        parsed.tax_amount,
        parsed.total_amount,
        parsed.iban,
        parsed.vat_id,
    ]
    field_hit_count = sum(value is not None for value in field_values)
    word_count = len(text.split())
    numeric_token_count = sum(token.isdigit() for token in text.split())

    return {
        "text_char_count": len(text),
        "word_count": word_count,
        "numeric_token_count": numeric_token_count,
        "field_hit_count": field_hit_count,
        "line_count": len(text.splitlines()),
        "extractable": int(len(text) >= 200 and field_hit_count >= 3),
        "image": image_path.name,
    }


def validate_training_frame(frame: pd.DataFrame) -> None:
    required_columns = [*FEATURE_COLUMNS, "extractable", "image"]
    missing_columns = sorted(set(required_columns) - set(frame.columns))
    if missing_columns:
        raise ValueError(f"Training data is missing columns: {', '.join(missing_columns)}.")
    if frame.empty:
        raise ValueError("Training data is empty.")
    if frame[required_columns].isnull().any().any():
        raise ValueError("Training data contains missing feature, label, or image values.")
    if frame["image"].duplicated().any():
        raise ValueError("Training data contains duplicate image samples.")

    if any(not pd.api.types.is_numeric_dtype(frame[column]) for column in [*FEATURE_COLUMNS, "extractable"]):
        raise ValueError("Training features and labels must have numeric data types.")
    numeric_values = frame[[*FEATURE_COLUMNS, "extractable"]].apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(numeric_values.to_numpy()).all():
        raise ValueError("Training data contains non-numeric or non-finite values.")
    if not set(numeric_values["extractable"].unique()).issubset({0, 1}):
        raise ValueError("Training labels must be binary values 0 or 1.")
    if (numeric_values[FEATURE_COLUMNS] < 0).any().any():
        raise ValueError("Training features cannot be negative.")
    if (numeric_values["field_hit_count"] > 10).any():
        raise ValueError("The field hit count cannot exceed 10.")


def split_training_data(
    frame: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    validate_training_frame(frame)
    class_counts = frame["extractable"].value_counts()
    if len(class_counts) != 2 or int(class_counts.min()) < 3:
        raise ValueError("At least three samples from each class are required for train/validation/test splits.")

    train_frame, remainder = train_test_split(
        frame,
        test_size=0.3,
        random_state=42,
        stratify=frame["extractable"],
    )
    validation_frame, test_frame = train_test_split(
        remainder,
        test_size=0.5,
        random_state=42,
        stratify=remainder["extractable"],
    )
    return train_frame, validation_frame, test_frame


def evaluate(pipeline: Pipeline, frame: pd.DataFrame) -> dict[str, float]:
    positive_class_index = list(pipeline.classes_).index(1)
    probabilities = pipeline.predict_proba(frame[FEATURE_COLUMNS])[:, positive_class_index]
    predictions = (probabilities >= 0.5).astype(int)
    return {
        "accuracy": float(accuracy_score(frame["extractable"], predictions)),
        "precision": float(precision_score(frame["extractable"], predictions, zero_division=0)),
        "recall": float(recall_score(frame["extractable"], predictions, zero_division=0)),
        "roc_auc": float(roc_auc_score(frame["extractable"], probabilities)),
    }


def build_feature_baseline(frame: pd.DataFrame) -> dict[str, dict[str, float]]:
    return {
        feature: {
            "mean": float(frame[feature].mean()),
            "std": float(frame[feature].std(ddof=0)),
        }
        for feature in FEATURE_COLUMNS
    }


def train(output_dir: Path, max_samples: int = 712) -> dict[str, float]:
    dataset_dir = output_dir / "dataset"
    dataset_dir.mkdir(parents=True, exist_ok=True)
    images = download_dataset(dataset_dir, max_samples)
    parser = InvoiceParserService()

    rows = []
    for image_path in images:
        row = build_feature_row(image_path, parser)
        if row:
            rows.append(row)

    frame = pd.DataFrame(rows)
    train_frame, validation_frame, test_frame = split_training_data(frame)
    pipeline = Pipeline(
        [
            (
                "preprocess",
                ColumnTransformer(
                    [("numeric", StandardScaler(), FEATURE_COLUMNS)],
                    remainder="drop",
                ),
            ),
            ("classifier", LogisticRegression(max_iter=1000, random_state=42)),
        ]
    )
    pipeline.fit(train_frame[FEATURE_COLUMNS], train_frame["extractable"])
    split_metrics = {
        "train": evaluate(pipeline, train_frame),
        "validation": evaluate(pipeline, validation_frame),
        "test": evaluate(pipeline, test_frame),
    }

    artifacts_dir = PROJECT_ROOT / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    model_path = artifacts_dir / "ocr_quality_candidate.joblib"
    joblib.dump(pipeline, model_path)
    baseline_path = artifacts_dir / "ocr_quality_candidate_baseline.json"
    baseline_path.write_text(
        json.dumps({"features": build_feature_baseline(train_frame)}, indent=2),
        encoding="utf-8",
    )

    tracking_uri = get_mlflow_tracking_uri()
    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_registry_uri(tracking_uri)
    mlflow.set_experiment("invoiceflow-ocr-quality")
    with mlflow.start_run(run_name="ocr-quality-logistic-regression"):
        mlflow.log_params(
            {
                "model": "LogisticRegression",
                "max_samples": max_samples,
                "train_fraction": 0.7,
                "validation_fraction": 0.15,
                "test_fraction": 0.15,
            }
        )
        mlflow.log_metrics(
            {
                f"{split}_{metric}": value
                for split, scores in split_metrics.items()
                for metric, value in scores.items()
            }
        )
        mlflow.log_artifact(str(model_path))
        model_info = mlflow.sklearn.log_model(
            pipeline,
            name="ocr_quality_model",
            input_example=train_frame[FEATURE_COLUMNS].head(1),
        )
        registered_model = mlflow.register_model(model_info.model_uri, MODEL_REGISTRY_NAME)
        client = mlflow.tracking.MlflowClient(tracking_uri=tracking_uri)
        client.set_registered_model_alias(
            MODEL_REGISTRY_NAME,
            "candidate",
            registered_model.version,
        )

        report = {
            "metrics": split_metrics,
            "sample_count": len(frame),
            "split_sizes": {
                "train": len(train_frame),
                "validation": len(validation_frame),
                "test": len(test_frame),
            },
            "model_registry_name": MODEL_REGISTRY_NAME,
            "candidate_version": str(registered_model.version),
        }
        report_path = artifacts_dir / "training_report.json"
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        mlflow.log_artifact(str(baseline_path))
        mlflow.log_artifact(str(report_path))
        mlflow.log_dict(
            {"dataset": "Voxel51/scanned_receipts", "license": "CC-BY-4.0", "features": FEATURE_COLUMNS},
            "dataset_manifest.json",
        )
        mlflow.set_tag("data_version", "Voxel51/scanned_receipts@2025-10-21")

    return split_metrics["test"]


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--max-samples", type=int, default=712)
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "data")
    args = parser.parse_args()
    print(json.dumps(train(args.output_dir, args.max_samples), indent=2))
