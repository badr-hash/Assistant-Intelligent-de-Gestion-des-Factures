from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

# Allow running the script directly via `python scripts/seed_data.py`.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import settings
from app.db.base import Base
from app.models.invoice import Invoice, ParseStatus


def run() -> None:
    engine = create_engine(settings.database_url, future=True)
    Base.metadata.create_all(engine)

    sample_rows = [
        Invoice(
            vendor_name="Acme Supplies GmbH",
            invoice_number="ACM-2026-001",
            invoice_date=date(2026, 2, 10),
            due_date=date(2026, 3, 10),
            currency="EUR",
            net_amount=Decimal("1000.00"),
            tax_amount=Decimal("190.00"),
            total_amount=Decimal("1190.00"),
            iban="DE44500105175407324931",
            vat_id="DE123456789",
            file_name="seed-acme-001.pdf",
            file_path="uploads/seed/seed-acme-001.pdf",
            parse_status=ParseStatus.success,
            parse_confidence=0.93,
            parsing_notes="Seed entry",
            raw_text_excerpt="Sample parsed invoice text",
            extracted_data={"seed": True},
        ),
        Invoice(
            vendor_name="Northwind Labs",
            invoice_number="NW-8871",
            invoice_date=date(2026, 1, 25),
            due_date=date(2026, 2, 25),
            currency="USD",
            net_amount=Decimal("800.00"),
            tax_amount=Decimal("0.00"),
            total_amount=Decimal("800.00"),
            file_name="seed-northwind-8871.pdf",
            file_path="uploads/seed/seed-northwind-8871.pdf",
            parse_status=ParseStatus.needs_review,
            parse_confidence=0.66,
            parsing_notes="Missing VAT ID and IBAN.",
            raw_text_excerpt="Sample parsed invoice text",
            extracted_data={"seed": True},
        ),
    ]

    with Session(engine) as db:
        for row in sample_rows:
            db.add(row)
        db.commit()

    print("Seed data inserted.")


if __name__ == "__main__":
    run()
