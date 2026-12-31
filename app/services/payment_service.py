from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from app.models.invoice import Invoice
from app.repositories.invoice_repository import InvoiceRepository


CSV_COLUMNS = {"date", "description", "amount", "currency", "reference"}
DUE_SOON_DAYS = 7


class PaymentImportError(ValueError):
    pass


@dataclass
class PaymentImportReport:
    matched: int = 0
    unmatched: int = 0
    ambiguous: int = 0
    invalid: int = 0
    issues: list[str] = field(default_factory=list)


class PaymentService:
    def __init__(self, db: Session):
        self.repo = InvoiceRepository(db)

    def import_csv(self, content: str) -> PaymentImportReport:
        reader = csv.DictReader(io.StringIO(content))
        original_headers = reader.fieldnames or []
        normalized_headers = [header.strip().casefold() for header in original_headers]
        if not original_headers or len(normalized_headers) != len(set(normalized_headers)):
            raise PaymentImportError("The CSV must have one header row with unique column names.")

        missing_columns = CSV_COLUMNS - set(normalized_headers)
        if missing_columns:
            missing = ", ".join(sorted(missing_columns))
            raise PaymentImportError(f"CSV is missing required columns: {missing}.")

        header_names = dict(zip(normalized_headers, original_headers))
        report = PaymentImportReport()
        for row_number, row in enumerate(reader, start=2):
            values = {
                name: (row.get(header_names[name]) or "").strip()
                for name in CSV_COLUMNS
            }
            if not any(values.values()):
                continue

            try:
                transaction_date = date.fromisoformat(values["date"])
                amount = self._parse_amount(values["amount"])
            except (InvalidOperation, ValueError):
                self._record_issue(report, "invalid", row_number, "invalid date or amount")
                continue

            reference = values["reference"]
            currency = values["currency"].upper()
            if not reference or not currency:
                self._record_issue(report, "unmatched", row_number, "missing reference or currency")
                continue

            candidates = self.repo.payment_candidates(reference, currency, abs(amount))
            if len(candidates) > 1:
                self._record_issue(report, "ambiguous", row_number, "reference, amount, and currency match multiple invoices")
            elif not candidates:
                self._record_issue(report, "unmatched", row_number, "no invoice matched")
            elif candidates[0].is_paid:
                self._record_issue(report, "unmatched", row_number, "invoice is already marked paid")
            else:
                self.repo.mark_paid(candidates[0], transaction_date)
                report.matched += 1

        return report

    def overview(self, today: date | None = None) -> dict[str, object]:
        current_date = today or date.today()
        return {
            "today": current_date,
            "due_soon_days": DUE_SOON_DAYS,
            "overdue_invoices": self.repo.list_overdue_unpaid(current_date),
            "due_soon_invoices": self.repo.list_unpaid_due_between(
                current_date,
                current_date + timedelta(days=DUE_SOON_DAYS),
            ),
            "duplicate_invoices": self.repo.assistant_duplicate_invoices(50),
            "iban_changes": self._iban_changes(self.repo.list_invoices_with_ibans()),
            "invoices": self.repo.list_payment_invoices(),
        }

    @staticmethod
    def _parse_amount(raw_value: str) -> Decimal:
        value = raw_value.strip().replace(" ", "").replace("'", "")
        if not value:
            raise InvalidOperation("amount is empty")

        if "," in value and "." in value:
            if value.rfind(",") > value.rfind("."):
                value = value.replace(".", "").replace(",", ".")
            else:
                value = value.replace(",", "")
        elif "," in value or "." in value:
            separator = "," if "," in value else "."
            integer, fraction = value.rsplit(separator, 1)
            if len(fraction) in {1, 2}:
                value = f"{integer}.{fraction}"
            elif len(fraction) == 3:
                value = value.replace(separator, "")
            else:
                raise InvalidOperation("amount has invalid precision")

        amount = Decimal(value)
        if not amount.is_finite():
            raise InvalidOperation("amount must be finite")
        return amount

    @staticmethod
    def _record_issue(report: PaymentImportReport, category: str, row_number: int, reason: str) -> None:
        setattr(report, category, getattr(report, category) + 1)
        if len(report.issues) < 20:
            report.issues.append(f"Row {row_number}: {reason}.")

    @staticmethod
    def _iban_changes(invoices: list[Invoice]) -> list[dict[str, object]]:
        latest_by_vendor: dict[str, Invoice] = {}
        reported_vendors: set[str] = set()
        changes: list[dict[str, object]] = []

        for invoice in invoices:
            vendor_name = (invoice.vendor_name or "").strip()
            iban = re.sub(r"\s+", "", (invoice.iban or "").upper())
            vendor_key = vendor_name.casefold()
            if not vendor_key or not iban:
                continue

            latest = latest_by_vendor.get(vendor_key)
            if latest is None:
                latest_by_vendor[vendor_key] = invoice
                continue

            latest_iban = re.sub(r"\s+", "", (latest.iban or "").upper())
            if vendor_key not in reported_vendors and latest_iban != iban:
                changes.append(
                    {
                        "vendor_name": latest.vendor_name,
                        "previous_iban": invoice.iban,
                        "new_iban": latest.iban,
                        "invoice_id": latest.id,
                    }
                )
                reported_vendors.add(vendor_key)

        return changes
