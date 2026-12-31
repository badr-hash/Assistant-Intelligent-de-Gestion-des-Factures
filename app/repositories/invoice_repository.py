from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.models.invoice import Invoice, ParseStatus


class InvoiceRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, invoice: Invoice) -> Invoice:
        self.db.add(invoice)
        self.db.commit()
        self.db.refresh(invoice)
        return invoice

    def get_by_id(self, invoice_id: int) -> Invoice | None:
        return self.db.get(Invoice, invoice_id)

    def update(self, invoice: Invoice) -> Invoice:
        self.db.add(invoice)
        self.db.commit()
        self.db.refresh(invoice)
        return invoice

    def delete(self, invoice: Invoice) -> None:
        self.db.delete(invoice)
        self.db.commit()

    def exists_duplicate(
        self,
        invoice_number: str | None,
        vendor_name: str | None,
        total_amount: Decimal | None,
        exclude_id: int | None = None,
    ) -> bool:
        if not invoice_number or not vendor_name or total_amount is None:
            return False

        stmt = select(func.count(Invoice.id)).where(
            Invoice.invoice_number == invoice_number,
            Invoice.vendor_name == vendor_name,
            Invoice.total_amount == total_amount,
        )
        if exclude_id is not None:
            stmt = stmt.where(Invoice.id != exclude_id)

        return bool(self.db.scalar(stmt) or 0)

    def list(
        self,
        search: str | None = None,
        status: ParseStatus | None = None,
        vendor: str | None = None,
        sort_by: str = "created_at",
        order: str = "desc",
    ) -> list[Invoice]:
        allowed_sorts: dict[str, Select] = {
            "created_at": Invoice.created_at,
            "vendor_name": Invoice.vendor_name,
            "invoice_number": Invoice.invoice_number,
            "invoice_date": Invoice.invoice_date,
            "total_amount": Invoice.total_amount,
            "parse_status": Invoice.parse_status,
        }
        sort_column = allowed_sorts.get(sort_by, Invoice.created_at)
        ordering = sort_column.desc() if order.lower() == "desc" else sort_column.asc()

        stmt = select(Invoice)

        if search:
            wildcard = f"%{search}%"
            stmt = stmt.where(
                or_(
                    Invoice.vendor_name.ilike(wildcard),
                    Invoice.invoice_number.ilike(wildcard),
                    Invoice.vat_id.ilike(wildcard),
                )
            )
        if status:
            stmt = stmt.where(Invoice.parse_status == status)
        if vendor:
            stmt = stmt.where(Invoice.vendor_name.ilike(f"%{vendor}%"))

        stmt = stmt.order_by(ordering)
        return list(self.db.scalars(stmt).all())

    def assistant_search(self, query: str, limit: int) -> list[Invoice]:
        wildcard = f"%{query}%"
        stmt = (
            select(Invoice)
            .where(
                or_(
                    Invoice.vendor_name.ilike(wildcard),
                    Invoice.invoice_number.ilike(wildcard),
                    Invoice.vat_id.ilike(wildcard),
                    Invoice.ice.ilike(wildcard),
                )
            )
            .order_by(Invoice.created_at.desc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def assistant_vendor_invoices(self, vendor: str, limit: int) -> list[Invoice]:
        stmt = (
            select(Invoice)
            .where(
                Invoice.vendor_name.ilike(f"%{vendor}%"),
                Invoice.total_amount.is_not(None),
            )
            .order_by(Invoice.created_at.desc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def assistant_due_invoices(self, on_or_before: date, limit: int) -> list[Invoice]:
        stmt = (
            select(Invoice)
            .where(Invoice.due_date.is_not(None), Invoice.due_date <= on_or_before)
            .order_by(Invoice.due_date.asc(), Invoice.id.asc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def assistant_duplicate_invoices(self, limit: int) -> list[Invoice]:
        stmt = (
            select(Invoice)
            .where(Invoice.is_duplicate.is_(True))
            .order_by(Invoice.created_at.desc())
            .limit(limit)
        )
        return list(self.db.scalars(stmt).all())

    def payment_candidates(self, invoice_number: str, currency: str, amount: Decimal) -> list[Invoice]:
        stmt = select(Invoice).where(
            Invoice.invoice_number == invoice_number,
            func.upper(Invoice.currency) == currency.upper(),
            Invoice.total_amount == amount,
        )
        return list(self.db.scalars(stmt).all())

    def mark_paid(self, invoice: Invoice, paid_at: date) -> Invoice:
        invoice.is_paid = True
        invoice.paid_at = paid_at
        return self.update(invoice)

    def list_unpaid_due_between(self, start: date, end: date) -> list[Invoice]:
        stmt = (
            select(Invoice)
            .where(
                Invoice.is_paid.is_(False),
                Invoice.due_date >= start,
                Invoice.due_date <= end,
            )
            .order_by(Invoice.due_date.asc(), Invoice.id.asc())
        )
        return list(self.db.scalars(stmt).all())

    def list_overdue_unpaid(self, today: date) -> list[Invoice]:
        stmt = (
            select(Invoice)
            .where(Invoice.is_paid.is_(False), Invoice.due_date < today)
            .order_by(Invoice.due_date.asc(), Invoice.id.asc())
        )
        return list(self.db.scalars(stmt).all())

    def list_payment_invoices(self, limit: int = 50) -> list[Invoice]:
        stmt = select(Invoice).order_by(Invoice.created_at.desc(), Invoice.id.desc()).limit(limit)
        return list(self.db.scalars(stmt).all())

    def list_invoices_with_ibans(self) -> list[Invoice]:
        stmt = (
            select(Invoice)
            .where(Invoice.vendor_name.is_not(None), Invoice.iban.is_not(None))
            .order_by(Invoice.created_at.desc(), Invoice.id.desc())
        )
        return list(self.db.scalars(stmt).all())

    def stats(self) -> dict[str, int]:
        total = self.db.scalar(select(func.count(Invoice.id))) or 0
        success = self.db.scalar(select(func.count(Invoice.id)).where(Invoice.parse_status == ParseStatus.success)) or 0
        needs_review = (
            self.db.scalar(select(func.count(Invoice.id)).where(Invoice.parse_status == ParseStatus.needs_review)) or 0
        )
        failed = self.db.scalar(select(func.count(Invoice.id)).where(Invoice.parse_status == ParseStatus.failed)) or 0

        return {
            "total": int(total),
            "success": int(success),
            "needs_review": int(needs_review),
            "failed": int(failed),
        }

    def upload_trend(self, days: int = 7) -> list[dict[str, object]]:
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=days - 1)
        invoices = list(
            self.db.scalars(select(Invoice.created_at).where(Invoice.created_at >= datetime.combine(start, datetime.min.time())))
        )

        counts = {start + timedelta(days=offset): 0 for offset in range(days)}
        for created_at in invoices:
            if created_at:
                created_date = created_at.date() if isinstance(created_at, datetime) else created_at
                if created_date in counts:
                    counts[created_date] += 1

        return [
            {
                "label": day.strftime("%a"),
                "date": day.isoformat(),
                "count": count,
            }
            for day, count in counts.items()
        ]
