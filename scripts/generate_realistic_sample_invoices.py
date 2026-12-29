from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class InvoiceItem:
    description: str
    qty: str
    unit_price: str
    line_total: str


@dataclass
class InvoiceDoc:
    file_name: str
    vendor_name: str
    vendor_line2: str
    vendor_line3: str
    customer_name: str
    customer_line2: str
    customer_line3: str
    invoice_number: str
    invoice_date: str
    due_date: str
    currency: str
    iban: str | None
    vat_id: str | None
    items: list[InvoiceItem]
    net_amount: str
    tax_amount: str
    total_amount: str


def esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def text_cmd(text: str, x: int, y: int, size: int = 10) -> str:
    return f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm ({esc(text)}) Tj ET"


def line_cmd(x1: int, y1: int, x2: int, y2: int, width: float = 1.0) -> str:
    return f"{width} w {x1} {y1} m {x2} {y2} l S"


def rect_cmd(x: int, y: int, w: int, h: int) -> str:
    return f"{x} {y} {w} {h} re S"


def build_invoice_stream(doc: InvoiceDoc) -> bytes:
    ops: list[str] = []

    # Header
    ops.append(text_cmd(doc.vendor_name, 50, 790, 16))
    ops.append(text_cmd(doc.vendor_line2, 50, 772, 10))
    ops.append(text_cmd(doc.vendor_line3, 50, 758, 10))
    ops.append(text_cmd("INVOICE", 430, 790, 20))
    ops.append(line_cmd(50, 748, 545, 748, 1.2))

    # Bill-to block
    ops.append(text_cmd("Bill To", 50, 720, 11))
    ops.append(text_cmd(doc.customer_name, 50, 704, 10))
    ops.append(text_cmd(doc.customer_line2, 50, 690, 10))
    ops.append(text_cmd(doc.customer_line3, 50, 676, 10))

    # Meta block
    ops.append(text_cmd(f"Invoice Number: {doc.invoice_number}", 320, 720, 10))
    ops.append(text_cmd(f"Invoice Date: {doc.invoice_date}", 320, 704, 10))
    ops.append(text_cmd(f"Due Date: {doc.due_date}", 320, 688, 10))
    ops.append(text_cmd(f"Currency: {doc.currency}", 320, 672, 10))
    if doc.vat_id:
        ops.append(text_cmd(f"VAT ID: {doc.vat_id}", 320, 656, 10))
    if doc.iban:
        ops.append(text_cmd(f"IBAN: {doc.iban}", 50, 650, 10))

    # Table header
    table_top = 625
    ops.append(rect_cmd(50, table_top - 180, 495, 180))
    ops.append(line_cmd(50, table_top - 24, 545, table_top - 24))
    ops.append(line_cmd(330, table_top, 330, table_top - 180))
    ops.append(line_cmd(390, table_top, 390, table_top - 180))
    ops.append(line_cmd(465, table_top, 465, table_top - 180))
    ops.append(text_cmd("Description", 56, table_top - 16, 10))
    ops.append(text_cmd("Qty", 350, table_top - 16, 10))
    ops.append(text_cmd("Unit", 405, table_top - 16, 10))
    ops.append(text_cmd("Amount", 475, table_top - 16, 10))

    # Table rows
    y = table_top - 44
    for item in doc.items[:5]:
        ops.append(text_cmd(item.description, 56, y, 10))
        ops.append(text_cmd(item.qty, 352, y, 10))
        ops.append(text_cmd(item.unit_price, 398, y, 10))
        ops.append(text_cmd(item.line_total, 470, y, 10))
        ops.append(line_cmd(50, y - 8, 545, y - 8, 0.5))
        y -= 28

    # Totals box
    ops.append(rect_cmd(320, 360, 225, 88))
    ops.append(text_cmd(f"Net Amount: {doc.net_amount} {doc.currency}", 330, 426, 10))
    ops.append(text_cmd(f"Tax Amount: {doc.tax_amount} {doc.currency}", 330, 408, 10))
    ops.append(line_cmd(326, 398, 539, 398, 0.8))
    ops.append(text_cmd(f"Total Amount: {doc.total_amount} {doc.currency}", 330, 382, 11))

    # Footer
    ops.append(text_cmd("Payment Terms: Please transfer the total by due date.", 50, 328, 9))
    if doc.iban:
        ops.append(text_cmd(f"Bank Account (IBAN): {doc.iban}", 50, 314, 9))
    ops.append(line_cmd(50, 300, 545, 300, 0.8))
    ops.append(text_cmd("Thank you for your business.", 50, 284, 10))

    return "\n".join(ops).encode("latin-1", errors="replace")


def write_pdf(stream_content: bytes, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    objects: list[bytes] = []

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(b"2 0 obj\n<< /Type /Pages /Count 1 /Kids [3 0 R] >>\nendobj\n")
    objects.append(
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>\nendobj\n"
    )
    objects.append(
        b"4 0 obj\n<< /Length "
        + str(len(stream_content)).encode("ascii")
        + b" >>\nstream\n"
        + stream_content
        + b"\nendstream\nendobj\n"
    )
    objects.append(b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    trailer = (
        "trailer\n"
        f"<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        "startxref\n"
        f"{xref_pos}\n"
        "%%EOF\n"
    )
    pdf.extend(trailer.encode("ascii"))
    out_path.write_bytes(pdf)


def generate() -> None:
    docs = [
        InvoiceDoc(
            file_name="invoice_acme_2026_001.pdf",
            vendor_name="Acme Supplies GmbH",
            vendor_line2="Rosenstrasse 10, 10178 Berlin",
            vendor_line3="contact@acme-supplies.de | +49 30 123456",
            customer_name="InvoiceFlow Demo GmbH",
            customer_line2="Friedrichstrasse 20",
            customer_line3="10117 Berlin",
            invoice_number="ACM-2026-001",
            invoice_date="2026-02-10",
            due_date="2026-03-10",
            currency="EUR",
            iban="DE44500105175407324931",
            vat_id="DE123456789",
            items=[
                InvoiceItem("Office Chairs - Model Pro", "4", "180.00", "720.00"),
                InvoiceItem("Desk Lamps", "6", "35.00", "210.00"),
                InvoiceItem("Cable Management Set", "3", "23.33", "69.99"),
            ],
            net_amount="999.99",
            tax_amount="190.00",
            total_amount="1189.99",
        ),
        InvoiceDoc(
            file_name="invoice_northwind_8871.pdf",
            vendor_name="Northwind Labs",
            vendor_line2="1440 Innovation Ave, Seattle, WA",
            vendor_line3="billing@northwindlabs.com | +1 206 555 0198",
            customer_name="InvoiceFlow Demo GmbH",
            customer_line2="Friedrichstrasse 20",
            customer_line3="10117 Berlin",
            invoice_number="NW-8871",
            invoice_date="2026-01-25",
            due_date="2026-02-25",
            currency="USD",
            iban=None,
            vat_id="US98A123456",
            items=[
                InvoiceItem("API Monitoring Subscription", "1", "550.00", "550.00"),
                InvoiceItem("Priority Support Add-on", "1", "250.00", "250.00"),
            ],
            net_amount="800.00",
            tax_amount="0.00",
            total_amount="800.00",
        ),
        InvoiceDoc(
            file_name="invoice_blueharbor_0042.pdf",
            vendor_name="Blue Harbor Consulting",
            vendor_line2="Elbchaussee 42, 22765 Hamburg",
            vendor_line3="finance@blueharbor.de | +49 40 2222333",
            customer_name="InvoiceFlow Demo GmbH",
            customer_line2="Friedrichstrasse 20",
            customer_line3="10117 Berlin",
            invoice_number="BH-0042",
            invoice_date="2026-02-15",
            due_date="2026-03-01",
            currency="EUR",
            iban="DE89370400440532013000",
            vat_id="DE267891234",
            items=[
                InvoiceItem("Process Analysis Workshop", "2", "750.00", "1500.00"),
                InvoiceItem("Implementation Blueprint", "1", "950.00", "950.00"),
            ],
            net_amount="2450.00",
            tax_amount="465.50",
            total_amount="2915.50",
        ),
        InvoiceDoc(
            file_name="invoice_globex_2207.pdf",
            vendor_name="Globex Corporation",
            vendor_line2="22 Fleet Street, London EC4Y 1AA",
            vendor_line3="ar@globex.co.uk | +44 20 7946 0012",
            customer_name="InvoiceFlow Demo GmbH",
            customer_line2="Friedrichstrasse 20",
            customer_line3="10117 Berlin",
            invoice_number="GLOB-2207",
            invoice_date="2026-03-01",
            due_date="2026-03-31",
            currency="GBP",
            iban=None,
            vat_id=None,
            items=[
                InvoiceItem("Quarterly Advisory Retainer", "1", "1200.00", "1200.00"),
            ],
            net_amount="1200.00",
            tax_amount="240.00",
            total_amount="1440.00",
        ),
        InvoiceDoc(
            file_name="invoice_minimal_review_case.pdf",
            vendor_name="Fresh Pixel Studio",
            vendor_line2="Torstrasse 99, 10119 Berlin",
            vendor_line3="hello@freshpixel.studio | +49 30 5550100",
            customer_name="InvoiceFlow Demo GmbH",
            customer_line2="Friedrichstrasse 20",
            customer_line3="10117 Berlin",
            invoice_number="FPS-17",
            invoice_date="2026-03-05",
            due_date="2026-03-20",
            currency="EUR",
            iban=None,
            vat_id=None,
            items=[
                InvoiceItem("Landing Page Design", "1", "450.00", "450.00"),
            ],
            net_amount="450.00",
            tax_amount="0.00",
            total_amount="450.00",
        ),
    ]

    output_dir = Path("sample_invoices")
    for doc in docs:
        stream = build_invoice_stream(doc)
        write_pdf(stream, output_dir / doc.file_name)

    print("Generated realistic invoice PDFs:")
    for file_path in sorted(output_dir.glob("*.pdf")):
        print(file_path)


if __name__ == "__main__":
    generate()
