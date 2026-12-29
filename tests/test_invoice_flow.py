from __future__ import annotations

from decimal import Decimal
from io import BytesIO

from PIL import Image
from pytesseract.pytesseract import TesseractNotFoundError
from app.core.config import settings
from app.models.invoice import Invoice, ParseStatus
from app.schemas.invoice import ParsedInvoiceData
from app.services.pdf_parser import InvoiceParserService


def test_upload_invoice_creates_record(authenticated_client, monkeypatch) -> None:
    def fake_parse_pdf(self, file_path):
        return ParsedInvoiceData(
            vendor_name="Test Vendor",
            invoice_number="TV-100",
            currency="EUR",
            total_amount=Decimal("123.45"),
            parse_status=ParseStatus.success,
            confidence=0.88,
            parsing_notes="ok",
            raw_text_excerpt="example",
            extraction_method="test",
        )

    monkeypatch.setattr(InvoiceParserService, "parse_pdf", fake_parse_pdf)

    response = authenticated_client.post(
        "/invoices/upload",
        files={"file": ("invoice.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/invoices/")

    list_response = authenticated_client.get("/invoices")
    assert list_response.status_code == 200
    assert "Test Vendor" in list_response.text
    assert "TV-100" in list_response.text


def test_upload_invoice_photo_creates_record(authenticated_client, monkeypatch) -> None:
    def fake_parse_image(_self, _file_path):
        return ParsedInvoiceData(
            vendor_name="Photo Vendor",
            invoice_number="PV-200",
            currency="EUR",
            total_amount=Decimal("45.67"),
            parse_status=ParseStatus.success,
            confidence=0.88,
            parsing_notes="ok",
            raw_text_excerpt="example",
            extraction_method="image_ocr",
        )

    image = BytesIO()
    Image.new("RGB", (10, 10), color="white").save(image, format="PNG")
    monkeypatch.setattr(InvoiceParserService, "parse_image", fake_parse_image)

    response = authenticated_client.post(
        "/invoices/upload",
        files={"photo": ("invoice.png", image.getvalue(), "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/invoices/")
    assert "Photo Vendor" in authenticated_client.get("/invoices").text


def test_upload_rejects_invalid_image(authenticated_client) -> None:
    response = authenticated_client.post(
        "/invoices/upload",
        files={"photo": ("invoice.png", b"not an image", "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/upload?error=Uploaded%20file%20is%20not%20a%20valid%20image." in response.headers["location"]


def test_upload_reports_missing_tesseract(authenticated_client, monkeypatch) -> None:
    def missing_tesseract(_self, _file_path):
        raise TesseractNotFoundError()

    image = BytesIO()
    Image.new("RGB", (10, 10), color="white").save(image, format="PNG")
    monkeypatch.setattr(InvoiceParserService, "parse_image", missing_tesseract)

    response = authenticated_client.post(
        "/invoices/upload",
        files={"photo": ("invoice.png", image.getvalue(), "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "Photo%20OCR%20requires%20Tesseract%20OCR" in response.headers["location"]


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
