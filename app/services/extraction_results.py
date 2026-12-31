from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aio_pika
from pydantic import ValidationError
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.schemas.invoice import ParsedInvoiceData
from app.services.invoice_service import InvoiceService
from app.services.rabbitmq import (
    EXTRACTION_RESULTS_QUEUE,
    declare_consumer_queue,
    retry_or_dead_letter,
    verify_service_token,
)

logger = logging.getLogger(__name__)


class PermanentExtractionMessageError(ValueError):
    pass


class InvoiceExtractionResultConsumer:
    def __init__(self, settings: Settings, session_factory: sessionmaker):
        self.settings = settings
        self.session_factory = session_factory
        self.connection: aio_pika.abc.AbstractRobustConnection | None = None
        self.channel: aio_pika.abc.AbstractChannel | None = None
        self.queue: aio_pika.abc.AbstractQueue | None = None

    async def start(self) -> None:
        if not self.settings.rabbitmq_url:
            raise RuntimeError("RABBITMQ_URL is required to consume extraction results.")
        if not self.settings.internal_service_token:
            raise RuntimeError("INTERNAL_SERVICE_TOKEN is required to consume extraction results.")
        self.connection = await aio_pika.connect_robust(self.settings.rabbitmq_url, timeout=10)
        self.channel = await self.connection.channel()
        await self.channel.set_qos(prefetch_count=10)
        self.queue = await declare_consumer_queue(self.channel, EXTRACTION_RESULTS_QUEUE)
        await self.queue.consume(self._on_message)

    async def stop(self) -> None:
        if self.queue is not None:
            await self.queue.cancel()
        if self.connection is not None and not self.connection.is_closed:
            await self.connection.close()

    async def _on_message(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            payload = json.loads(message.body)
            if not isinstance(payload, dict) or not verify_service_token(
                payload,
                self.settings.internal_service_token,
            ):
                raise PermanentExtractionMessageError("Extraction result authentication failed.")
            invoice_id = payload.get("invoice_id")
            job_id = payload.get("job_id")
            parsed_data = payload.get("parsed_data")
            if type(invoice_id) is not int or not isinstance(job_id, str) or not isinstance(parsed_data, dict):
                raise PermanentExtractionMessageError("Extraction result has an invalid shape.")
            parsed = ParsedInvoiceData.model_validate(parsed_data)
            if parsed.parse_status.value == "processing":
                raise PermanentExtractionMessageError("Extraction result cannot have processing status.")

            await asyncio.to_thread(self._apply_result, invoice_id, job_id, parsed)
        except (json.JSONDecodeError, ValidationError, PermanentExtractionMessageError) as exc:
            logger.error("Discarding invalid extraction result: %s", exc)
            await message.reject(requeue=False)
        except Exception:
            logger.exception("Could not save extraction result.")
            await retry_or_dead_letter(message, EXTRACTION_RESULTS_QUEUE)
        else:
            await message.ack()

    def _apply_result(self, invoice_id: int, job_id: str, parsed: ParsedInvoiceData) -> bool:
        with self.session_factory() as db:
            return InvoiceService(db, self.settings).apply_extraction_result(invoice_id, job_id, parsed)
