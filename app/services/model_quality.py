from __future__ import annotations

from typing import Any


FEATURE_COLUMNS = (
    "text_char_count",
    "word_count",
    "numeric_token_count",
    "field_hit_count",
    "line_count",
)


def build_quality_report(
    predictions: list[dict[str, Any]],
    baseline: dict[str, dict[str, float]] | None,
    active_model_version: str,
) -> dict[str, Any]:
    current_model_predictions = [
        row for row in predictions if row["model_version"] == active_model_version
    ]
    labeled = [row for row in current_model_predictions if row["actual_label"] is not None]
    correct = sum(row["prediction"] == row["actual_label"] for row in labeled)
    true_positive = sum(
        row["prediction"] == "extractable" and row["actual_label"] == "extractable"
        for row in labeled
    )
    predicted_positive = sum(row["prediction"] == "extractable" for row in labeled)
    actual_positive = sum(row["actual_label"] == "extractable" for row in labeled)

    metrics = None
    if labeled:
        metrics = {
            "accuracy": correct / len(labeled),
            "precision": true_positive / predicted_positive if predicted_positive else 0.0,
            "recall": true_positive / actual_positive if actual_positive else 0.0,
        }

    feature_drift = None
    if baseline is not None and current_model_predictions:
        feature_drift = {}
        for feature in FEATURE_COLUMNS:
            reference = baseline[feature]
            values = [float(row["features"][feature]) for row in current_model_predictions]
            current_mean = sum(values) / len(values)
            standard_deviation = float(reference["std"])
            reference_mean = float(reference["mean"])
            standardized_shift = (
                (current_mean - reference_mean) / standard_deviation if standard_deviation > 0 else None
            )
            drift_detected = (
                abs(standardized_shift) >= 2.0
                if standardized_shift is not None
                else current_mean != reference_mean
            )
            feature_drift[feature] = {
                "reference_mean": reference_mean,
                "current_mean": current_mean,
                "standardized_shift": standardized_shift,
                "drift_detected": drift_detected,
            }

    return {
        "prediction_count": len(predictions),
        "active_model_version": active_model_version,
        "active_model_prediction_count": len(current_model_predictions),
        "labeled_prediction_count": len(labeled),
        "metrics": metrics,
        "feature_drift": feature_drift,
    }
