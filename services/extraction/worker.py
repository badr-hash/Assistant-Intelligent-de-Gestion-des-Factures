from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import aio_pika
from prometheus_client import Counter
from pytesseract.pytesseract import TesseractNotFoundError

from app.core.config import Settings
from app.schemas.invoice import ParsedInvoiceData
from app.services.document_storage import DocumentStorage, create_document_storage
from app.services.pdf_parser import InvoiceParserService
from app.services.rabbitmq import (
    EXTRACTION_QUEUE,
    EXTRACTION_RESULTS_QUEUE,
    declare_consumer_queue,
    publish_event,
    retry_or_dead_letter,
    verify_service_token,
)

logger = logging.getLogger(__name__)


class PermanentExtractionTaskError(ValueError):
    pass


class ExtractionWorker:
    def __init__(
        self,
        settings: Settings,
        state_path: Path | None = None,
        storage: DocumentStorage | None = None,
        parser: InvoiceParserService | None = None,
    ):
        self.settings = settings
        self.state_path = state_path or settings.extraction_state_path
        self.storage = storage or create_document_storage(settings)
        self.parser = parser or InvoiceParserService()
        self.connection: aio_pika.abc.AbstractRobustConnection | None = None
        self.channel: aio_pika.abc.AbstractChannel | None = None
        self.queue: aio_pika.abc.AbstractQueue | None = None
        self.ready = False
        self._initialize_state()

    async def start(self) -> None:
        if not self.settings.rabbitmq_url or not self.settings.internal_service_token:
            raise RuntimeError("RabbitMQ and INTERNAL_SERVICE_TOKEN must be configured for extraction.")
        if not self.settings.minio_endpoint:
            raise RuntimeError("MINIO_ENDPOINT must be configured for extraction.")
        self.connection = await aio_pika.connect_robust(self.settings.rabbitmq_url, timeout=10)
        self.channel = await self.connection.channel()
        await self.channel.set_qos(prefetch_count=1)
        self.queue = await declare_consumer_queue(self.channel, EXTRACTION_QUEUE)
        await self.queue.consume(self._on_message)
        self.ready = True

    async def stop(self) -> None:
        self.ready = False
        if self.queue is not None:
            await self.queue.cancel()
        if self.connection is not None and not self.connection.is_closed:
            await self.connection.close()

    async def process_payload(self, payload: dict[str, Any]) -> bool:
        if not verify_service_token(payload, self.settings.internal_service_token):
            raise PermanentExtractionTaskError("Extraction task authentication failed.")

        invoice_id = payload.get("invoice_id")
        job_id = payload.get("job_id")
        object_name = payload.get("object_name")
        file_name = payload.get("file_name")
        content_type = payload.get("content_type")
        if (
            type(invoice_id) is not int
            or invoice_id < 1
            or not isinstance(job_id, str)
            or not job_id
            or len(job_id) > 64
            or not isinstance(object_name, str)
            or not isinstance(file_name, str)
            or content_type not in {"application/pdf", "application/x-pdf", "image/jpeg", "image/png"}
        ):
            raise PermanentExtractionTaskError("Extraction task has an invalid shape.")

        try:
            self.storage.validate(object_name)
        except ValueError as exc:
            raise PermanentExtractionTaskError("Extraction task contains an invalid document key.") from exc

        if self._is_processed(job_id):
            return False

        parsed = await asyncio.to_thread(self._extract_document, object_name, content_type)
        result = {
            "invoice_id": invoice_id,
            "job_id": job_id,
            "service_token": self.settings.internal_service_token,
            "parsed_data": parsed.model_dump(mode="json"),
        }
        await publish_event(
            self.settings.rabbitmq_url or "",
            EXTRACTION_RESULTS_QUEUE,
            result,
            job_id,
        )
        self._mark_processed(job_id)
        return True

    async def _on_message(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            payload = json.loads(message.body)
            if not isinstance(payload, dict):
                raise PermanentExtractionTaskError("Extraction task must be a JSON object.")
            processed = await self.process_payload(payload)
        except (json.JSONDecodeError, PermanentExtractionTaskError) as exc:
            logger.error("Discarding invalid extraction task: %s", exc)
            await message.reject(requeue=False)
        except Exception:
            logger.exception("Extraction task failed.")
            await retry_or_dead_letter(message, EXTRACTION_QUEUE)
        else:
            extraction_jobs.labels(outcome="processed" if processed else "duplicate").inc()
            await message.ack()

    def _extract_document(self, object_name: str, content_type: str) -> ParsedInvoiceData:
        content = self.storage.get(object_name)
        suffix = {
            "application/pdf": ".pdf",
            "application/x-pdf": ".pdf",
            "image/jpeg": ".jpg",
            "image/png": ".png",
        }[content_type]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / f"invoice{suffix}"
            path.write_bytes(content)
            try:
                if content_type.startswith("image/"):
                    return self.parser.parse_image(path)
                return self.parser.parse_pdf(path)
            except TesseractNotFoundError:
                return ParsedInvoiceData(
                    parse_status="failed",
                    confidence=0.0,
                    parsing_notes="Image extraction failed because Tesseract OCR is unavailable.",
                    extraction_method="image_ocr",
                )

    def _initialize_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.state_path) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS processed_jobs "
                "(job_id TEXT PRIMARY KEY, completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )

    def _is_processed(self, job_id: str) -> bool:
        with sqlite3.connect(self.state_path) as connection:
            return connection.execute(
                "SELECT 1 FROM processed_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone() is not None

    def _mark_processed(self, job_id: str) -> None:
        with sqlite3.connect(self.state_path) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO processed_jobs (job_id) VALUES (?)",
                (job_id,),
            )


extraction_jobs = Counter(
    "invoiceflow_extraction_jobs",
    "Extraction jobs completed or deduplicated",
    ["outcome"],
)
