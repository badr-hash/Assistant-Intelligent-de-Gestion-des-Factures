from __future__ import annotations

import secrets
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.model_quality import build_quality_report
from app.services.ocr_quality_model import OCRQualityModel
from app.services.prediction_history import PredictionHistory
from services.extraction.worker import ExtractionWorker, extraction_jobs


class OCRFeatureRequest(BaseModel):
    text_char_count: int = Field(ge=0)
    word_count: int = Field(ge=0)
    numeric_token_count: int = Field(ge=0)
    field_hit_count: int = Field(ge=0, le=10)
    line_count: int = Field(ge=0)


class OCRFeaturePrediction(BaseModel):
    prediction: Literal["extractable", "needs_review"]
    probability_extractable: float
    prediction_id: int
    model_version: str


class OCRPredictionFeedback(BaseModel):
    actual_label: Literal["extractable", "needs_review"]


ocr_quality_model = OCRQualityModel()
ocr_predictions = Counter(
    "invoiceflow_ocr_predictions",
    "OCR quality predictions served",
    ["prediction"],
)
ocr_prediction_latency = Histogram(
    "invoiceflow_ocr_prediction_seconds",
    "OCR quality prediction latency",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = ExtractionWorker(settings)
    await worker.start()
    app.state.worker = worker
    try:
        yield
    finally:
        await worker.stop()


app = FastAPI(title="InvoiceFlow Extraction", lifespan=lifespan)


def require_internal_service_token(
    service_token: str | None = Header(default=None, alias="X-Service-Token"),
) -> None:
    expected_token = settings.internal_service_token
    if not expected_token or not service_token or not secrets.compare_digest(
        service_token.encode("utf-8"),
        expected_token.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing service token.")


@app.get("/health")
def health(request: Request) -> dict[str, str]:
    worker: ExtractionWorker = request.app.state.worker
    if not worker.ready:
        raise HTTPException(status_code=503, detail="Extraction worker is not ready.")
    return {"status": "ok"}


@app.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/predict/ocr-quality", response_model=OCRFeaturePrediction)
def predict_ocr_quality(
    features: OCRFeatureRequest,
    _: None = Depends(require_internal_service_token),
) -> OCRFeaturePrediction:
    started = time.perf_counter()
    try:
        prediction, probability = ocr_quality_model.predict(features.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="OCR quality model is unavailable.") from exc
    prediction_id = PredictionHistory(settings.prediction_history_db_path).record(
        features.model_dump(),
        prediction,
        probability,
        ocr_quality_model.model_version,
    )
    ocr_predictions.labels(prediction=prediction).inc()
    ocr_prediction_latency.observe(time.perf_counter() - started)
    return OCRFeaturePrediction(
        prediction=prediction,
        probability_extractable=probability,
        prediction_id=prediction_id,
        model_version=ocr_quality_model.model_version,
    )


@app.post("/api/predictions/{prediction_id}/feedback")
def record_ocr_prediction_feedback(
    prediction_id: int,
    feedback: OCRPredictionFeedback,
    _: None = Depends(require_internal_service_token),
) -> dict[str, str]:
    updated = PredictionHistory(settings.prediction_history_db_path).record_label(
        prediction_id,
        feedback.actual_label,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Prediction not found.")
    return {"status": "labeled"}


@app.get("/api/monitoring/model-quality")
def model_quality_report(
    _: None = Depends(require_internal_service_token),
) -> dict[str, object]:
    history = PredictionHistory(settings.prediction_history_db_path)
    return build_quality_report(
        history.recent(),
        ocr_quality_model.baseline,
        ocr_quality_model.model_version,
    )
