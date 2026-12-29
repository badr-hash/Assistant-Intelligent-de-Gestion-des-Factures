from __future__ import annotations

import json
import os
from pathlib import Path

import httpx


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FEATURE_COLUMNS = (
    "text_char_count",
    "word_count",
    "numeric_token_count",
    "field_hit_count",
    "line_count",
)


def main() -> None:
    api_key = os.getenv("PREDICTION_API_KEY")
    if not api_key:
        raise RuntimeError("Set PREDICTION_API_KEY before running the drift simulation.")

    baseline_path = PROJECT_ROOT / "artifacts" / "ocr_quality_baseline.json"
    if not baseline_path.exists():
        raise FileNotFoundError(f"Training baseline not found: {baseline_path}")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))["features"]

    endpoint = os.getenv("INVOICEFLOW_API_URL", "http://127.0.0.1:8000").rstrip("/")
    shifted_features = {}
    for feature in FEATURE_COLUMNS:
        reference = baseline[feature]
        shift = max(float(reference["std"]) * 4, 1.0)
        value = max(0, round(float(reference["mean"]) + shift))
        shifted_features[feature] = min(value, 10) if feature == "field_hit_count" else value

    with httpx.Client(timeout=10) as client:
        for _ in range(20):
            response = client.post(
                f"{endpoint}/api/predict/ocr-quality",
                headers={"X-API-Key": api_key},
                json=shifted_features,
            )
            response.raise_for_status()

    print("Submitted 20 synthetic shifted-feature predictions; no ground-truth labels were fabricated.")
    print(f"Review drift at {endpoint}/api/monitoring/model-quality.")


if __name__ == "__main__":
    main()
