from __future__ import annotations

import secrets
import time

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field

from app.core.config import settings
from services.assistant.service import AssistantServiceError, InvoiceAssistantService


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class InvoiceCitationResponse(BaseModel):
    id: int
    vendor_name: str | None
    invoice_number: str | None


class ChatResponse(BaseModel):
    text: str
    citations: list[InvoiceCitationResponse]


assistant_requests = Counter(
    "invoiceflow_assistant_requests",
    "Assistant requests by outcome",
    ["outcome"],
)
assistant_request_duration = Histogram(
    "invoiceflow_assistant_request_duration_seconds",
    "Assistant request duration in seconds",
)

app = FastAPI(title="InvoiceFlow Assistant")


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
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/chat", response_model=ChatResponse)
def chat(
    payload: ChatRequest,
    _: None = Depends(require_internal_service_token),
) -> ChatResponse:
    started = time.perf_counter()
    try:
        answer = InvoiceAssistantService(settings).answer(payload.question)
    except AssistantServiceError as exc:
        assistant_requests.labels(outcome="error").inc()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    assistant_requests.labels(outcome="success").inc()
    assistant_request_duration.observe(time.perf_counter() - started)
    return ChatResponse(
        text=answer.text,
        citations=[
            InvoiceCitationResponse(
                id=citation.id,
                vendor_name=citation.vendor_name,
                invoice_number=citation.invoice_number,
            )
            for citation in answer.citations
        ],
    )
