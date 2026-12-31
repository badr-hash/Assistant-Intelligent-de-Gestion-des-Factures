from __future__ import annotations

import logging
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.invoice import Invoice, ParseStatus
from app.repositories.invoice_repository import InvoiceRepository
from app.schemas.invoice import InvoiceUpdate, ParsedInvoiceData
from app.services.document_storage import DocumentStorage, DocumentStorageError, create_document_storage

logger = logging.getLogger(__name__)


class InvoiceService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        storage: DocumentStorage | None = None,
    ):
        self.db = db
        self.settings = settings
        self.repo = InvoiceRepository(db)
        self.storage = storage or create_document_storage(settings)

    def create_from_upload(self, upload: UploadFile) -> Invoice:
        content_type = (upload.content_type or "").lower()
        image_types = {"image/jpeg": "JPEG", "image/png": "PNG"}
        if content_type not in {"application/pdf", "application/x-pdf", *image_types}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only PDF, JPEG, and PNG uploads are supported.",
            )

        content = upload.file.read(self.settings.max_upload_size_bytes + 1)
        if len(content) > self.settings.max_upload_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds {self.settings.max_upload_size_mb}MB limit.",
            )

        if content_type in image_types:
            try:
                with Image.open(BytesIO(content)) as image:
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

        safe_name = (upload.filename or "invoice.pdf").replace("/", "_").replace("\\", "_")
        object_name = f"{self.settings.uploads_dir.name}/{self._date_path()}/{uuid4().hex}_{safe_name}"
        self.storage.put(object_name, content, content_type)

        invoice = Invoice(
            file_name=safe_name,
            file_path=object_name,
            parse_status=ParseStatus.processing,
            parsing_notes="Extraction queued.",
            extraction_job_id=uuid4().hex,
        )

        try:
            return self.repo.create(invoice)
        except SQLAlchemyError:
            try:
                self.storage.delete(object_name)
            except DocumentStorageError:
                logger.exception("Could not clean up uploaded object after invoice creation failed.")
            raise

    def apply_extraction_result(
        self,
        invoice_id: int,
        job_id: str,
        parsed: ParsedInvoiceData,
    ) -> bool:
        invoice = self.repo.get_by_id(invoice_id)
        if (
            invoice is None
            or invoice.extraction_job_id != job_id
            or invoice.parse_status != ParseStatus.processing
        ):
            return False
        if parsed.parse_status == ParseStatus.processing:
            raise ValueError("Extraction results cannot leave an invoice in processing status.")

        invoice.vendor_name = parsed.vendor_name
        invoice.invoice_number = parsed.invoice_number
        invoice.invoice_date = parsed.invoice_date
        invoice.due_date = parsed.due_date
        invoice.currency = parsed.currency
        invoice.net_amount = parsed.net_amount
        invoice.tax_amount = parsed.tax_amount
        invoice.total_amount = parsed.total_amount
        invoice.iban = parsed.iban
        invoice.vat_id = parsed.vat_id
        invoice.ice = parsed.ice
        invoice.parse_status = parsed.parse_status
        invoice.parse_confidence = parsed.confidence
        invoice.parsing_notes = parsed.parsing_notes
        invoice.raw_text_excerpt = parsed.raw_text_excerpt
        invoice.extracted_data = parsed.model_dump(mode="json")
        invoice.is_duplicate = self.repo.exists_duplicate(
            invoice.invoice_number,
            invoice.vendor_name,
            invoice.total_amount,
            exclude_id=invoice.id,
        )
        self.repo.update(invoice)
        return True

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
        try:
            self.storage.validate(invoice.file_path)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stored invoice file is outside the uploads directory.",
            ) from exc

        self.repo.delete(invoice)
        try:
            self.storage.delete(invoice.file_path)
        except DocumentStorageError as exc:
            logger.exception("Invoice %s was deleted, but its file could not be removed.", invoice.id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Invoice was deleted, but its uploaded file could not be removed.",
            ) from exc

    @staticmethod
    def _date_path() -> str:
        from datetime import datetime

        return datetime.utcnow().strftime("%Y/%m/%d")
