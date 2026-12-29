from __future__ import annotations

import csv
import logging
import secrets
import time
from datetime import datetime
from io import StringIO
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.dependencies import get_db
from app.models.invoice import ParseStatus
from app.repositories.invoice_repository import InvoiceRepository
from app.schemas.invoice import InvoiceUpdate
from app.services.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_session_token,
    get_session_email,
    safe_next_path,
    verify_admin_credentials,
)
from app.services.invoice_service import InvoiceService
from app.services.model_quality import build_quality_report
from app.services.ocr_quality_model import OCRQualityModel
from app.services.prediction_history import PredictionHistory

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")
ocr_quality_model = OCRQualityModel()
logger = logging.getLogger(__name__)

ocr_predictions = Counter(
    "invoiceflow_ocr_predictions_total",
    "OCR quality predictions served",
    ["prediction"],
)
ocr_prediction_latency = Histogram(
    "invoiceflow_ocr_prediction_seconds",
    "OCR quality prediction latency",
)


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


def require_prediction_api_key(
    api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    expected_api_key = settings.prediction_api_key
    if not settings.prediction_api_key_configured or not expected_api_key:
        raise HTTPException(status_code=503, detail="Prediction API key is not configured.")
    if api_key is None or not secrets.compare_digest(
        api_key.encode("utf-8"),
        expected_api_key.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


def _parse_status(value: str | None) -> ParseStatus | None:
    if not value:
        return None
    try:
        return ParseStatus(value)
    except ValueError:
        return None


def _secure_cookie() -> bool:
    return settings.environment.casefold() in {"production", "prod"}


def _verify_csrf_token(request: Request, form_token: str | None = None) -> None:
    csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME)
    provided_token = form_token or request.headers.get("X-CSRF-Token")
    if (
        csrf_cookie is None
        or provided_token is None
        or not secrets.compare_digest(csrf_cookie.encode("utf-8"), provided_token.encode("utf-8"))
    ):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")


def _render_login(
    request: Request,
    next_path: str | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    csrf_token = request.cookies.get(CSRF_COOKIE_NAME) or secrets.token_urlsafe(32)
    response = templates.TemplateResponse(
        request,
        "login.html",
        {
            "auth_configured": settings.auth_configured,
            "csrf_token": csrf_token,
            "error": error,
            "next_path": safe_next_path(next_path),
        },
        status_code=status_code,
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        httponly=True,
        secure=_secure_cookie(),
        samesite="strict",
        max_age=600,
    )
    return response


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next_path: str | None = Query(default=None, alias="next")) -> Response:
    session_email = get_session_email(request.cookies.get(SESSION_COOKIE_NAME), settings.secret_key)
    if session_email and settings.admin_email and session_email.casefold() == settings.admin_email.casefold():
        return RedirectResponse(url="/", status_code=303)
    return _render_login(request, next_path)


@router.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    email: str = Form(),
    password: str = Form(),
    csrf_token: str = Form(),
    next_path: str = Form(default="/", alias="next"),
) -> Response:
    if not settings.auth_configured or not settings.admin_email or not settings.admin_password_hash or not settings.secret_key:
        return _render_login(
            request,
            next_path,
            "Authentication is not configured. Set ADMIN_EMAIL, ADMIN_PASSWORD_HASH, and SECRET_KEY.",
            status_code=503,
        )

    _verify_csrf_token(request, csrf_token)

    if not verify_admin_credentials(
        email,
        password,
        settings.admin_email,
        settings.admin_password_hash,
    ):
        return _render_login(request, next_path, "Invalid email or password.", status_code=401)

    response = RedirectResponse(url=safe_next_path(next_path), status_code=303)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        create_session_token(email, settings.secret_key),
        httponly=True,
        secure=_secure_cookie(),
        samesite="lax",
        max_age=8 * 60 * 60,
        path="/",
    )
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return response


@router.post("/logout")
def logout(request: Request, csrf_token: str = Form()) -> RedirectResponse:
    session_email = get_session_email(request.cookies.get(SESSION_COOKIE_NAME), settings.secret_key)
    if not session_email:
        return RedirectResponse(url="/login", status_code=303)
    _verify_csrf_token(request, csrf_token)

    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return response


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    repo = InvoiceRepository(db)
    stats = repo.stats()
    latest = repo.list(sort_by="created_at", order="desc")[:6]
    trend = repo.upload_trend(7)
    max_uploads = max((int(day["count"]) for day in trend), default=0)
    trend_bars = [
        {
            **day,
            "height": 8 if int(day["count"]) == 0 else round(max(18, int(day["count"]) / max(max_uploads, 1) * 100)),
        }
        for day in trend
    ]

    total = stats["total"]
    if total:
        success_end = round(stats["success"] / total * 100)
        review_end = success_end + round(stats["needs_review"] / total * 100)
        status_chart_style = (
            f"conic-gradient(#10b981 0 {success_end}%, "
            f"#f59e0b {success_end}% {review_end}%, "
            f"#f43f5e {review_end}% 100%)"
        )
    else:
        status_chart_style = "conic-gradient(#e2e8f0 0 100%)"

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "stats": stats,
            "latest_invoices": latest,
            "trend_bars": trend_bars,
            "status_chart_style": status_chart_style,
        },
    )


@router.post("/api/predict/ocr-quality", response_model=OCRFeaturePrediction)
def predict_ocr_quality(
    features: OCRFeatureRequest,
    _: None = Depends(require_prediction_api_key),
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


@router.post("/api/predictions/{prediction_id}/feedback")
def record_ocr_prediction_feedback(
    prediction_id: int,
    feedback: OCRPredictionFeedback,
    _: None = Depends(require_prediction_api_key),
) -> dict[str, str]:
    updated = PredictionHistory(settings.prediction_history_db_path).record_label(
        prediction_id,
        feedback.actual_label,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Prediction not found.")
    return {"status": "labeled"}


@router.get("/api/monitoring/model-quality")
def model_quality_report(
    _: None = Depends(require_prediction_api_key),
) -> dict[str, object]:
    history = PredictionHistory(settings.prediction_history_db_path)
    return build_quality_report(
        history.recent(),
        ocr_quality_model.baseline,
        ocr_quality_model.model_version,
    )


@router.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, message: str | None = None, error: str | None = None) -> HTMLResponse:
    return templates.TemplateResponse(request, "upload.html", {"message": message, "error": error})


@router.post("/invoices/upload")
def upload_invoice(
    request: Request,
    file: UploadFile | None = File(default=None),
    photo: UploadFile | None = File(default=None),
    csrf_token: str | None = Form(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    _verify_csrf_token(request, csrf_token)
    selected_uploads = [upload for upload in (file, photo) if upload is not None and upload.filename]
    if len(selected_uploads) != 1:
        detail = "Choose either a file or a photo, not both." if selected_uploads else "Choose a file or photo to upload."
        return RedirectResponse(url=f"/upload?error={detail}", status_code=303)

    service = InvoiceService(db, settings)
    try:
        invoice = service.create_from_upload(selected_uploads[0])
    except HTTPException as exc:
        return RedirectResponse(url=f"/upload?error={exc.detail}", status_code=303)
    except Exception:
        logger.exception("Invoice upload failed unexpectedly.")
        return RedirectResponse(url="/upload?error=Upload failed unexpectedly.", status_code=303)

    return RedirectResponse(
        url=f"/invoices/{invoice.id}?message=Invoice uploaded successfully.",
        status_code=303,
    )


@router.get("/invoices", response_class=HTMLResponse)
def list_page(
    request: Request,
    search: str | None = None,
    status: str | None = None,
    vendor: str | None = None,
    sort: str = "created_at",
    order: str = "desc",
    message: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    repo = InvoiceRepository(db)
    parsed_status = _parse_status(status)
    invoices = repo.list(search=search, status=parsed_status, vendor=vendor, sort_by=sort, order=order)
    return templates.TemplateResponse(
        request,
        "invoices/list.html",
        {
            "invoices": invoices,
            "message": message,
            "error": error,
            "search": search or "",
            "status": status or "",
            "vendor": vendor or "",
            "sort": sort,
            "order": order,
            "parse_statuses": list(ParseStatus),
        },
    )


@router.get("/invoices/table", response_class=HTMLResponse)
def list_table_partial(
    request: Request,
    search: str | None = Query(default=None),
    status: str | None = Query(default=None),
    vendor: str | None = Query(default=None),
    sort: str = "created_at",
    order: str = "desc",
    db: Session = Depends(get_db),
) -> HTMLResponse:
    repo = InvoiceRepository(db)
    invoices = repo.list(search=search, status=_parse_status(status), vendor=vendor, sort_by=sort, order=order)
    return templates.TemplateResponse(
        request,
        "invoices/_table.html",
        {
            "invoices": invoices,
            "sort": sort,
            "order": order,
            "search": search or "",
            "status": status or "",
            "vendor": vendor or "",
        },
    )


@router.get("/invoices/export.csv")
def export_csv(
    db: Session = Depends(get_db),
    search: str | None = None,
    status: str | None = None,
    vendor: str | None = None,
) -> Response:
    repo = InvoiceRepository(db)
    invoices = repo.list(search=search, status=_parse_status(status), vendor=vendor)

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "id",
            "vendor_name",
            "invoice_number",
            "invoice_date",
            "due_date",
            "currency",
            "net_amount",
            "tax_amount",
            "total_amount",
            "parse_status",
            "parse_confidence",
            "is_duplicate",
            "created_at",
        ]
    )
    for invoice in invoices:
        writer.writerow(
            [
                invoice.id,
                invoice.vendor_name,
                invoice.invoice_number,
                invoice.invoice_date,
                invoice.due_date,
                invoice.currency,
                invoice.net_amount,
                invoice.tax_amount,
                invoice.total_amount,
                invoice.parse_status.value,
                invoice.parse_confidence,
                invoice.is_duplicate,
                invoice.created_at,
            ]
        )

    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=invoices-{datetime.utcnow().date()}.csv"},
    )


@router.get("/invoices/{invoice_id}", response_class=HTMLResponse)
def invoice_detail(
    request: Request,
    invoice_id: int,
    message: str | None = None,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    repo = InvoiceRepository(db)
    invoice = repo.get_by_id(invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    return templates.TemplateResponse(
        request,
        "invoices/detail.html",
        {
            "invoice": invoice,
            "message": message,
            "uploaded_file_url": f"/{invoice.file_path}",
        },
    )


@router.post("/invoices/{invoice_id}/delete")
def delete_invoice(
    invoice_id: int,
    request: Request,
    csrf_token: str | None = Form(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    _verify_csrf_token(request, csrf_token)
    repo = InvoiceRepository(db)
    invoice = repo.get_by_id(invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    service = InvoiceService(db, settings)
    try:
        service.delete_invoice(invoice)
    except HTTPException as exc:
        return RedirectResponse(url=f"/invoices?error={exc.detail}", status_code=303)

    return RedirectResponse(url="/invoices?message=Invoice%20and%20original%20file%20deleted.", status_code=303)


@router.get("/invoices/{invoice_id}/edit", response_class=HTMLResponse)
def edit_invoice_page(request: Request, invoice_id: int, db: Session = Depends(get_db)) -> HTMLResponse:
    repo = InvoiceRepository(db)
    invoice = repo.get_by_id(invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    return templates.TemplateResponse(
        request,
        "invoices/edit.html",
        {"invoice": invoice, "parse_statuses": list(ParseStatus)},
    )


@router.post("/invoices/{invoice_id}/edit")
def update_invoice(
    invoice_id: int,
    request: Request,
    csrf_token: str | None = Form(default=None),
    db: Session = Depends(get_db),
    vendor_name: str | None = Form(default=None),
    invoice_number: str | None = Form(default=None),
    invoice_date: str | None = Form(default=None),
    due_date: str | None = Form(default=None),
    currency: str | None = Form(default=None),
    net_amount: str | None = Form(default=None),
    tax_amount: str | None = Form(default=None),
    total_amount: str | None = Form(default=None),
    iban: str | None = Form(default=None),
    vat_id: str | None = Form(default=None),
    parse_status: str = Form(default=ParseStatus.needs_review.value),
    parse_confidence: float | None = Form(default=None),
    parsing_notes: str | None = Form(default=None),
) -> RedirectResponse:
    repo = InvoiceRepository(db)
    invoice = repo.get_by_id(invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    _verify_csrf_token(request, csrf_token)

    payload = InvoiceUpdate(
        vendor_name=vendor_name or None,
        invoice_number=invoice_number or None,
        invoice_date=invoice_date or None,
        due_date=due_date or None,
        currency=currency or None,
        net_amount=net_amount or None,
        tax_amount=tax_amount or None,
        total_amount=total_amount or None,
        iban=iban or None,
        vat_id=vat_id or None,
        parse_status=ParseStatus(parse_status),
        parse_confidence=parse_confidence,
        parsing_notes=parsing_notes,
    )

    service = InvoiceService(db, settings)
    service.update_invoice(invoice, payload)
    return RedirectResponse(url=f"/invoices/{invoice_id}?message=Invoice updated.", status_code=303)
