from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError
from pytesseract.pytesseract import TesseractNotFoundError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.invoice import Invoice
from app.repositories.invoice_repository import InvoiceRepository
from app.schemas.invoice import InvoiceUpdate
from app.services.pdf_parser import InvoiceParserService

logger = logging.getLogger(__name__)


class InvoiceService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings
        self.repo = InvoiceRepository(db)
        self.parser = InvoiceParserService()

    def create_from_upload(self, upload: UploadFile) -> Invoice:
        content_type = (upload.content_type or "").lower()
        image_types = {"image/jpeg": "JPEG", "image/png": "PNG"}
        if content_type not in {"application/pdf", "application/x-pdf", *image_types}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only PDF, JPEG, and PNG uploads are supported.",
            )

        destination = self._save_upload(upload)
        try:
            if content_type in image_types:
                try:
                    with Image.open(destination) as image:
                        image_format = image.format
                        image.verify()
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Uploaded file is not a valid image.",
                    ) from exc

                if image_format != image_types[content_type]:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Image content does not match its file type.",
                    )

                try:
                    parsed = self.parser.parse_image(destination)
                except TesseractNotFoundError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=(
                            "Photo OCR requires Tesseract OCR. Install Tesseract, add it to PATH, "
                            "and restart InvoiceFlow."
                        ),
                    ) from exc
            else:
                parsed = self.parser.parse_pdf(destination)
        except HTTPException:
            destination.unlink(missing_ok=True)
            raise

        invoice = Invoice(
            vendor_name=parsed.vendor_name,
            invoice_number=parsed.invoice_number,
            invoice_date=parsed.invoice_date,
            due_date=parsed.due_date,
            currency=parsed.currency,
            net_amount=parsed.net_amount,
            tax_amount=parsed.tax_amount,
            total_amount=parsed.total_amount,
            iban=parsed.iban,
            vat_id=parsed.vat_id,
            file_name=upload.filename or destination.name,
            file_path=str(destination.relative_to(self.settings.uploads_dir.parent)),
            parse_status=parsed.parse_status,
            parse_confidence=parsed.confidence,
            parsing_notes=parsed.parsing_notes,
            raw_text_excerpt=parsed.raw_text_excerpt,
            extracted_data=parsed.model_dump(mode="json"),
        )

        invoice.is_duplicate = self.repo.exists_duplicate(
            invoice.invoice_number,
            invoice.vendor_name,
            invoice.total_amount,
        )

        return self.repo.create(invoice)

    def update_invoice(self, invoice: Invoice, payload: InvoiceUpdate) -> Invoice:
        data = payload.model_dump()
        for key, value in data.items():
            setattr(invoice, key, value)

        invoice.is_duplicate = self.repo.exists_duplicate(
            invoice.invoice_number,
            invoice.vendor_name,
            invoice.total_amount,
            exclude_id=invoice.id,
        )
        return self.repo.update(invoice)

    def delete_invoice(self, invoice: Invoice) -> None:
        uploads_root = self.settings.uploads_dir.resolve()
        stored_file = (self.settings.uploads_dir.parent / invoice.file_path).resolve()
        try:
            stored_file.relative_to(uploads_root)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stored invoice file is outside the uploads directory.",
            ) from exc

        if stored_file.exists() and not stored_file.is_file():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stored invoice path is not a file.",
            )

        self.repo.delete(invoice)
        try:
            stored_file.unlink(missing_ok=True)
        except OSError as exc:
            logger.exception("Invoice %s was deleted, but its file could not be removed.", invoice.id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Invoice was deleted, but its uploaded file could not be removed.",
            ) from exc

    def _save_upload(self, upload: UploadFile) -> Path:
        uploads_root = self.settings.uploads_dir
        uploads_root.mkdir(parents=True, exist_ok=True)

        dated_folder = uploads_root / self._date_path()
        dated_folder.mkdir(parents=True, exist_ok=True)

        safe_name = (upload.filename or "invoice.pdf").replace("/", "_").replace("\\", "_")
        filename = f"{uuid4().hex}_{safe_name}"
        destination = dated_folder / filename

        size_limit = self.settings.max_upload_size_bytes
        written = 0

        with destination.open("wb") as target:
            while chunk := upload.file.read(1024 * 1024):
                written += len(chunk)
                if written > size_limit:
                    destination.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File exceeds {self.settings.max_upload_size_mb}MB limit.",
                    )
                target.write(chunk)

        upload.file.seek(0)
        logger.info("Saved upload to %s", destination)
        return destination

    @staticmethod
    def _date_path() -> str:
        from datetime import datetime

        return datetime.utcnow().strftime("%Y/%m/%d")
