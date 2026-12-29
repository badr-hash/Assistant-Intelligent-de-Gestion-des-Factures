from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import joblib
import mlflow
import mlflow.sklearn
from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.mlflow_config import MODEL_REGISTRY_NAME, get_mlflow_tracking_uri


ACTIVE_MODEL_PATH = PROJECT_ROOT / "artifacts" / "ocr_quality.joblib"


def _client() -> MlflowClient:
    tracking_uri = get_mlflow_tracking_uri()
    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_registry_uri(tracking_uri)
    return MlflowClient(tracking_uri=tracking_uri)


def _get_alias(client: MlflowClient, alias: str):
    try:
        return client.get_model_version_by_alias(MODEL_REGISTRY_NAME, alias)
    except MlflowException as exc:
        if (
            exc.error_code == "INVALID_PARAMETER_VALUE"
            and str(exc).endswith(f"Registered model alias {alias} not found.")
        ):
            return None
        raise


def _load_registered_model(version: str):
    return mlflow.sklearn.load_model(f"models:/{MODEL_REGISTRY_NAME}/{version}")


def _load_baseline(client: MlflowClient, version: str) -> dict[str, dict[str, float]]:
    version_info = client.get_model_version(MODEL_REGISTRY_NAME, version)
    artifact_path = client.download_artifacts(
        version_info.run_id,
        "ocr_quality_candidate_baseline.json",
    )
    return json.loads(Path(artifact_path).read_text(encoding="utf-8"))["features"]


def _activate_model(model, version: str, baseline: dict[str, dict[str, float]]) -> None:
    ACTIVE_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = ACTIVE_MODEL_PATH.with_suffix(".joblib.tmp")
    joblib.dump({"model": model, "version": version, "baseline": baseline}, temporary_path)
    temporary_path.replace(ACTIVE_MODEL_PATH)


def promote_model(version: str) -> float:
    client = _client()
    candidate = _get_alias(client, "candidate")
    if candidate is None or str(candidate.version) != version:
        raise ValueError(f"Version {version} is not the current candidate model.")

    version_info = client.get_model_version(MODEL_REGISTRY_NAME, version)
    metrics = client.get_run(version_info.run_id).data.metrics
    if "test_accuracy" not in metrics:
        raise ValueError(f"Candidate version {version} has no held-out test evaluation.")

    model = _load_registered_model(version)
    baseline = _load_baseline(client, version)
    current_production = _get_alias(client, "production")
    if current_production is not None:
        client.set_registered_model_alias(
            MODEL_REGISTRY_NAME,
            "previous",
            current_production.version,
        )
    client.set_registered_model_alias(MODEL_REGISTRY_NAME, "production", version)
    _activate_model(model, version, baseline)
    return float(metrics["test_accuracy"])


def rollback_model() -> str:
    client = _client()
    previous = _get_alias(client, "previous")
    if previous is None:
        raise ValueError("There is no previous production model to roll back to.")

    model = _load_registered_model(previous.version)
    baseline = _load_baseline(client, previous.version)
    current_production = _get_alias(client, "production")
    client.set_registered_model_alias(
        MODEL_REGISTRY_NAME,
        "production",
        previous.version,
    )
    if current_production is not None:
        client.set_registered_model_alias(
            MODEL_REGISTRY_NAME,
            "previous",
            current_production.version,
        )
    _activate_model(model, str(previous.version), baseline)
    return str(previous.version)


def main() -> None:
    parser = argparse.ArgumentParser(description="Explicitly promote or roll back the OCR quality model.")
    subparsers = parser.add_subparsers(dest="action", required=True)
    promote_parser = subparsers.add_parser("promote")
    promote_parser.add_argument("--version", required=True)
    subparsers.add_parser("rollback")
    args = parser.parse_args()

    if args.action == "promote":
        test_accuracy = promote_model(args.version)
        print(f"Promoted model version {args.version} (test accuracy: {test_accuracy:.4f}).")
    else:
        version = rollback_model()
        print(f"Rolled production back to model version {version}.")


if __name__ == "__main__":
    main()
