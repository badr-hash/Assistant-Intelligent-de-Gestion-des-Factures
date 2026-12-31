from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.models.invoice import ParseStatus


class ParsedInvoiceData(BaseModel):
    vendor_name: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    net_amount: Decimal | None = None
    tax_amount: Decimal | None = None
    total_amount: Decimal | None = None
    iban: str | None = None
    vat_id: str | None = None
    ice: str | None = None

    parse_status: ParseStatus = ParseStatus.needs_review
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    parsing_notes: str = ""
    raw_text_excerpt: str = ""
    extraction_method: str = ""


class InvoiceUpdate(BaseModel):
    vendor_name: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    net_amount: Decimal | None = None
    tax_amount: Decimal | None = None
    total_amount: Decimal | None = None
    iban: str | None = None
    vat_id: str | None = None
    ice: str | None = None
    parse_status: ParseStatus
    parse_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    parsing_notes: str | None = None

    @field_validator("net_amount", "tax_amount", "total_amount", mode="before")
    @classmethod
    def accept_decimal_comma(cls, value: object) -> object:
        if isinstance(value, str) and "," in value and "." not in value:
            return value.replace(",", ".")
        return value
