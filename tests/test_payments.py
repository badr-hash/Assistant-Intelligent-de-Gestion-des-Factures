from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from app.models.invoice import Invoice, ParseStatus
from app.services.payment_service import PaymentImportError, PaymentService


def _create_invoice(
    db,
    *,
    invoice_number: str,
    vendor_name: str = "Northwind Labs",
    amount: str = "123.45",
    currency: str = "EUR",
    due_date: date | None = None,
    iban: str | None = None,
    is_duplicate: bool = False,
    is_paid: bool = False,
) -> Invoice:
    invoice = Invoice(
        vendor_name=vendor_name,
        invoice_number=invoice_number,
        total_amount=Decimal(amount),
        currency=currency,
        due_date=due_date,
        iban=iban,
        file_name=f"{invoice_number}.pdf",
        file_path=f"payments/{uuid4().hex}.pdf",
        parse_status=ParseStatus.success,
        is_duplicate=is_duplicate,
        is_paid=is_paid,
        paid_at=date(2026, 12, 1) if is_paid else None,
    )
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


def test_bank_csv_marks_only_unique_exact_matches_paid(authenticated_client) -> None:
    with authenticated_client.app.state.session_factory() as db:
        invoice = _create_invoice(db, invoice_number="INV-42")
        report = PaymentService(db).import_csv(
            "date,description,amount,currency,reference\n"
            "2026-12-31,Invoice payment,-123.45,EUR,INV-42\n"
            "2026-12-31,Wrong amount,-123.44,EUR,INV-42\n"
            "not-a-date,Invalid row,123.45,EUR,INV-42\n"
        )

        db.refresh(invoice)
        assert report.matched == 1
        assert report.unmatched == 1
        assert report.invalid == 1
        assert invoice.is_paid is True
        assert invoice.paid_at == date(2026, 12, 31)


def test_bank_csv_does_not_mark_ambiguous_references_paid(authenticated_client) -> None:
    with authenticated_client.app.state.session_factory() as db:
        first = _create_invoice(db, invoice_number="INV-DUP")
        second = _create_invoice(db, invoice_number="INV-DUP")

        report = PaymentService(db).import_csv(
            "date,description,amount,currency,reference\n"
            "2026-12-31,Invoice payment,123.45,EUR,INV-DUP\n"
        )

        db.refresh(first)
        db.refresh(second)
        assert report.ambiguous == 1
        assert first.is_paid is False
        assert second.is_paid is False


def test_payment_overview_lists_due_duplicates_and_iban_changes(authenticated_client) -> None:
    today = date(2026, 12, 31)
    with authenticated_client.app.state.session_factory() as db:
        overdue = _create_invoice(
            db,
            invoice_number="NW-OLD",
            due_date=date(2026, 12, 30),
            iban="DE44500105175407324931",
        )
        due_soon = _create_invoice(
            db,
            invoice_number="NW-NEW",
            due_date=date(2027, 1, 3),
            iban="DE89370400440532013000",
            is_duplicate=True,
        )

        overview = PaymentService(db).overview(today)

    assert [invoice.id for invoice in overview["overdue_invoices"]] == [overdue.id]
    assert [invoice.id for invoice in overview["due_soon_invoices"]] == [due_soon.id]
    assert [invoice.id for invoice in overview["duplicate_invoices"]] == [due_soon.id]
    changes = overview["iban_changes"]
    assert len(changes) == 1
    assert changes[0]["previous_iban"] == "DE44500105175407324931"
    assert changes[0]["new_iban"] == "DE89370400440532013000"


def test_payment_import_rejects_csv_without_required_headers(authenticated_client) -> None:
    with authenticated_client.app.state.session_factory() as db:
        with pytest.raises(PaymentImportError, match="missing required columns"):
            PaymentService(db).import_csv("date,amount\n2026-12-31,10.00\n")


def test_payment_page_import_requires_csrf_and_matches_bank_row(authenticated_client) -> None:
    with authenticated_client.app.state.session_factory() as db:
        invoice = _create_invoice(db, invoice_number="INV-CSV")

    rejected = authenticated_client.post(
        "/payments/import",
        files={"file": ("statement.csv", b"date,description,amount,currency,reference\n", "text/csv")},
        data={"csrf_token": "invalid"},
    )
    assert rejected.status_code == 403

    csrf_token = authenticated_client.cookies.get("invoiceflow_csrf")
    response = authenticated_client.post(
        "/payments/import",
        files={
            "file": (
                "statement.csv",
                b"date,description,amount,currency,reference\n2026-12-31,Payment,-123.45,EUR,INV-CSV\n",
                "text/csv",
            )
        },
        data={"csrf_token": csrf_token},
    )

    assert response.status_code == 200
    assert "Matched: 1" in response.text
    with authenticated_client.app.state.session_factory() as db:
        refreshed = db.get(Invoice, invoice.id)
        assert refreshed is not None
        assert refreshed.is_paid is True
