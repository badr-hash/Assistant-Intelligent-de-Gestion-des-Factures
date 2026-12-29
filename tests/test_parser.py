from __future__ import annotations

from decimal import Decimal

from app.models.invoice import ParseStatus
from app.services.pdf_parser import InvoiceParserService


SAMPLE_TEXT = """
Acme Industrial GmbH
Invoice Number: INV-2026-1001
Invoice Date: 2026-02-10
Due Date: 2026-03-12
VAT ID: DE123456789
IBAN: DE44 5001 0517 5407 3249 31
Net Amount: 1,000.00 EUR
VAT 19%: 190.00 EUR
Total Amount: 1,190.00 EUR
"""


def test_parse_text_extracts_key_fields() -> None:
    parser = InvoiceParserService()

    parsed = parser.parse_text(SAMPLE_TEXT)

    assert parsed.vendor_name == "Acme Industrial GmbH"
    assert parsed.invoice_number == "INV-2026-1001"
    assert str(parsed.invoice_date) == "2026-02-10"
    assert str(parsed.due_date) == "2026-03-12"
    assert parsed.currency == "EUR"
    assert parsed.total_amount is not None
    assert float(parsed.total_amount) == 1190.00
    assert parsed.iban == "DE44500105175407324931"
    assert parsed.vat_id == "DE123456789"
    assert parsed.parse_status in {ParseStatus.success, ParseStatus.needs_review}


def test_parse_text_handles_empty_input() -> None:
    parser = InvoiceParserService()
    parsed = parser.parse_text("\n  \n")

    assert parsed.parse_status == ParseStatus.failed
    assert parsed.confidence == 0.0


def test_parse_text_extracts_french_invoice_fields_and_whole_amounts() -> None:
    parsed = InvoiceParserService().parse_text(
        """
        FACTURE
        #12345
        Celia Naudin
        Date d'emission: 01/01/2026
        Sous total: 2 450€
        TVA (20%): 490€
        TOTAL: 2 940€
        """
    )

    assert parsed.vendor_name == "Celia Naudin"
    assert parsed.invoice_number == "12345"
    assert str(parsed.invoice_date) == "2026-01-01"
    assert parsed.currency == "EUR"
    assert parsed.net_amount == Decimal("2450")
    assert parsed.tax_amount == Decimal("490")
    assert parsed.total_amount == Decimal("2940")
    assert parsed.parse_status == ParseStatus.success


def test_parse_image_extracts_text_with_ocr(tmp_path, monkeypatch) -> None:
    import pytesseract
    from PIL import Image

    image_path = tmp_path / "invoice.png"
    Image.new("RGB", (10, 10), color="white").save(image_path)
    monkeypatch.setattr(pytesseract, "image_to_string", lambda _: SAMPLE_TEXT)

    parsed = InvoiceParserService().parse_image(image_path)

    assert parsed.vendor_name == "Acme Industrial GmbH"
    assert parsed.invoice_number == "INV-2026-1001"
    assert parsed.total_amount is not None
    assert parsed.extraction_method == "image_ocr"
