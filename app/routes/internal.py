from __future__ import annotations

import secrets
from datetime import date

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import settings
from app.dependencies import get_db
from app.models.invoice import Invoice
from app.repositories.invoice_repository import InvoiceRepository


router = APIRouter(prefix="/internal/assistant/invoices", tags=["internal"])


def require_internal_service_token(
    service_token: str | None = Header(default=None, alias="X-Service-Token"),
) -> None:
    expected_token = settings.internal_service_token
    if not expected_token or not service_token or not secrets.compare_digest(
        service_token.encode("utf-8"),
        expected_token.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing service token.")


def _invoice_data(invoice: Invoice) -> dict[str, object]:
    return {
        "id": invoice.id,
        "vendor_name": invoice.vendor_name,
        "invoice_number": invoice.invoice_number,
        "invoice_date": invoice.invoice_date.isoformat() if invoice.invoice_date else None,
        "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        "currency": invoice.currency,
        "total_amount": str(invoice.total_amount) if invoice.total_amount is not None else None,
        "parse_status": invoice.parse_status.value,
    }


@router.get("/search", dependencies=[Depends(require_internal_service_token)])
def search_invoices(
    query: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=10, ge=1, le=25),
    db: Session = Depends(get_db),
) -> dict[str, list[dict[str, object]]]:
    if not query.strip():
        raise HTTPException(status_code=422, detail="query must contain non-whitespace characters.")
    invoices = InvoiceRepository(db).assistant_search(query.strip(), limit)
    return {"invoices": [_invoice_data(invoice) for invoice in invoices]}


@router.get("/by-vendor", dependencies=[Depends(require_internal_service_token)])
def invoices_by_vendor(
    vendor: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=10, ge=1, le=101),
    db: Session = Depends(get_db),
) -> dict[str, list[dict[str, object]]]:
    if not vendor.strip():
        raise HTTPException(status_code=422, detail="vendor must contain non-whitespace characters.")
    invoices = InvoiceRepository(db).assistant_vendor_invoices(vendor.strip(), limit)
    return {"invoices": [_invoice_data(invoice) for invoice in invoices]}


@router.get("/due", dependencies=[Depends(require_internal_service_token)])
def due_invoices(
    on_or_before: date,
    limit: int = Query(default=10, ge=1, le=25),
    db: Session = Depends(get_db),
) -> dict[str, list[dict[str, object]]]:
    invoices = InvoiceRepository(db).assistant_due_invoices(on_or_before, limit)
    return {"invoices": [_invoice_data(invoice) for invoice in invoices]}


@router.get("/duplicates", dependencies=[Depends(require_internal_service_token)])
def duplicate_invoices(
    limit: int = Query(default=10, ge=1, le=25),
    db: Session = Depends(get_db),
) -> dict[str, list[dict[str, object]]]:
    invoices = InvoiceRepository(db).assistant_duplicate_invoices(limit)
    return {"invoices": [_invoice_data(invoice) for invoice in invoices]}
