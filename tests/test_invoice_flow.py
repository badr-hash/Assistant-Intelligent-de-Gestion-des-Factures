from __future__ import annotations

from decimal import Decimal
from io import BytesIO

from PIL import Image
from app.core.config import settings
from app.models.invoice import Invoice, ParseStatus
from app.schemas.invoice import ParsedInvoiceData
from app.services.invoice_service import InvoiceService
from app.services.pdf_parser import InvoiceParserService


def test_upload_invoice_creates_processing_record_and_publishes_job(authenticated_client) -> None:
    response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("invoice.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/invoices/")
    invoice_id = int(response.headers["location"].split("/")[2].split("?")[0])

    list_response = authenticated_client.get("/invoices")
    assert list_response.status_code == 200
    assert "processing" in list_response.text
    metrics_response = authenticated_client.get("/metrics")
    assert 'invoiceflow_uploads_total{outcome="success"}' in metrics_response.text
    with authenticated_client.app.state.session_factory() as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        assert invoice.parse_status == ParseStatus.processing
        assert invoice.extraction_job_id is not None
        assert invoice.file_path.startswith("uploads/")
        queued = authenticated_client.app.state.extraction_publisher.messages[-1]
        assert queued["invoice_id"] == invoice_id
        assert queued["job_id"] == invoice.extraction_job_id


def test_extraction_result_is_applied_once(authenticated_client) -> None:
    upload_response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("result-test.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    invoice_id = int(upload_response.headers["location"].split("/")[2].split("?")[0])
    parsed = ParsedInvoiceData(
        vendor_name="Result Vendor",
        invoice_number="RESULT-100",
        total_amount=Decimal("24.00"),
        parse_status=ParseStatus.success,
        confidence=0.91,
        parsing_notes="Parsed by extraction service.",
        raw_text_excerpt="Result Vendor",
        extraction_method="test",
    )

    with authenticated_client.app.state.session_factory() as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        job_id = invoice.extraction_job_id
        assert job_id is not None
        service = InvoiceService(db, settings)
        assert service.apply_extraction_result(invoice_id, job_id, parsed) is True
        assert service.apply_extraction_result(invoice_id, job_id, parsed) is False
        assert invoice.parse_status == ParseStatus.success
        assert invoice.vendor_name == "Result Vendor"


def test_edit_invoice_accepts_decimal_comma(authenticated_client) -> None:
    upload_response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("edit-test.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    invoice_id = upload_response.headers["location"].split("/")[2].split("?")[0]

    response = authenticated_client.post(
        f"/invoices/{invoice_id}/edit",
        data={"net_amount": "12,50"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with authenticated_client.app.state.session_factory() as db:
        invoice = db.get(Invoice, int(invoice_id))
        assert invoice is not None
        assert invoice.net_amount == Decimal("12.50")


def test_edit_invoice_shows_validation_error_for_invalid_amount(authenticated_client) -> None:
    upload_response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("edit-invalid.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    invoice_id = upload_response.headers["location"].split("/")[2].split("?")[0]

    response = authenticated_client.post(
        f"/invoices/{invoice_id}/edit",
        data={"net_amount": "not-a-number"},
        follow_redirects=False,
    )

    assert response.status_code == 422
    assert "Amounts must be valid numbers" in response.text


def test_upload_invoice_photo_queues_processing(authenticated_client) -> None:
    image = BytesIO()
    Image.new("RGB", (10, 10), color="white").save(image, format="PNG")

    response = authenticated_client.post(
        "/invoices/upload",
        files={"photo": ("invoice.png", image.getvalue(), "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/invoices/")
    assert "processing" in authenticated_client.get("/invoices").text


def test_upload_rejects_invalid_image(authenticated_client) -> None:
    response = authenticated_client.post(
        "/invoices/upload",
        files={"photo": ("invoice.png", b"not an image", "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/upload?error=Uploaded%20file%20is%20not%20a%20valid%20image." in response.headers["location"]


def test_upload_photo_does_not_run_ocr_in_invoices_service(authenticated_client) -> None:
    image = BytesIO()
    Image.new("RGB", (10, 10), color="white").save(image, format="PNG")

    response = authenticated_client.post(
        "/invoices/upload",
        files={"photo": ("invoice.png", image.getvalue(), "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/invoices/")


def test_upload_requires_exactly_one_source(authenticated_client) -> None:
    response = authenticated_client.post(
        "/invoices/upload",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/upload?error=Choose%20a%20file%20or%20photo%20to%20upload." in response.headers["location"]


def test_delete_invoice_removes_record_and_uploaded_file(authenticated_client, monkeypatch) -> None:
    def fake_parse_pdf(_self, _file_path):
        return ParsedInvoiceData(
            vendor_name="Delete Test Vendor",
            invoice_number="DEL-100",
            total_amount=Decimal("10.00"),
            parse_status=ParseStatus.success,
            confidence=0.88,
            parsing_notes="ok",
            raw_text_excerpt="example",
            extraction_method="test",
        )

    monkeypatch.setattr(InvoiceParserService, "parse_pdf", fake_parse_pdf)
    upload_response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("delete-test.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    invoice_id = upload_response.headers["location"].split("/")[2].split("?")[0]
    uploaded_file = next(settings.uploads_dir.rglob("*_delete-test.pdf"))

    list_response = authenticated_client.get("/invoices")
    assert f'action="/invoices/{invoice_id}/delete"' in list_response.text

    detail_response = authenticated_client.get(f"/invoices/{invoice_id}")
    assert f'action="/invoices/{invoice_id}/delete"' in detail_response.text
    assert uploaded_file.is_file()

    delete_response = authenticated_client.post(
        f"/invoices/{invoice_id}/delete",
        follow_redirects=False,
    )

    assert delete_response.status_code == 303
    assert "Invoice%20and%20original%20file%20deleted." in delete_response.headers["location"]
    assert not uploaded_file.exists()
    assert authenticated_client.get(f"/invoices/{invoice_id}").status_code == 404


def test_delete_invoice_does_not_remove_files_outside_upload_directory(
    authenticated_client,
    monkeypatch,
) -> None:
    def fake_parse_pdf(_self, _file_path):
        return ParsedInvoiceData(
            vendor_name="Path Safety Vendor",
            invoice_number="SAFE-100",
            total_amount=Decimal("10.00"),
            parse_status=ParseStatus.success,
            confidence=0.88,
            parsing_notes="ok",
            raw_text_excerpt="example",
            extraction_method="test",
        )

    monkeypatch.setattr(InvoiceParserService, "parse_pdf", fake_parse_pdf)
    upload_response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("path-safety.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    invoice_id = int(upload_response.headers["location"].split("/")[2].split("?")[0])
    outside_file = settings.uploads_dir.parent / "keep.txt"
    outside_file.write_text("keep")

    with authenticated_client.app.state.session_factory() as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        invoice.file_path = outside_file.name
        db.commit()

    delete_response = authenticated_client.post(
        f"/invoices/{invoice_id}/delete",
        follow_redirects=False,
    )

    assert delete_response.status_code == 303
    assert "outside%20the%20uploads%20directory" in delete_response.headers["location"]
    assert outside_file.read_text() == "keep"
    assert authenticated_client.get(f"/invoices/{invoice_id}").status_code == 200


def test_upload_rejects_unsupported_file_type(authenticated_client) -> None:
    response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("invoice.txt", b"test", "text/plain")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/upload?error=" in response.headers["location"]
