from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.core.config import Settings
from app.schemas.invoice import ParsedInvoiceData
from services.extraction.worker import ExtractionWorker, PermanentExtractionTaskError


class _MemoryStorage:
    def __init__(self) -> None:
        self.validated: list[str] = []

    def validate(self, object_name: str) -> None:
        self.validated.append(object_name)

    def put(self, object_name: str, content: bytes, content_type: str) -> None:
        raise NotImplementedError

    def get(self, object_name: str) -> bytes:
        return b"invoice document"

    def delete(self, object_name: str) -> None:
        raise NotImplementedError


class _CountingParser:
    def __init__(self) -> None:
        self.calls = 0

    def parse_pdf(self, _path: Path) -> ParsedInvoiceData:
        self.calls += 1
        return ParsedInvoiceData(
            vendor_name="Test Vendor",
            invoice_number="INV-100",
            parse_status="success",
            confidence=0.9,
            parsing_notes="Parsed",
            extraction_method="test",
        )


def test_extraction_worker_is_idempotent_for_completed_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        rabbitmq_url="amqp://worker:password@rabbitmq:5672/",
        internal_service_token="test-service-token",
        uploads_dir=tmp_path / "uploads",
    )
    storage = _MemoryStorage()
    parser = _CountingParser()
    worker = ExtractionWorker(
        settings,
        state_path=tmp_path / "worker.sqlite",
        storage=storage,
        parser=parser,
    )
    published: list[dict[str, object]] = []

    async def fake_publish(
        _broker_url: str,
        _routing_key: str,
        payload: dict[str, object],
        _message_id: str,
    ) -> None:
        published.append(payload)

    monkeypatch.setattr("services.extraction.worker.publish_event", fake_publish)
    payload = {
        "invoice_id": 7,
        "job_id": "job-7",
        "object_name": "uploads/2026/01/01/invoice.pdf",
        "file_name": "invoice.pdf",
        "content_type": "application/pdf",
        "service_token": "test-service-token",
    }

    assert asyncio.run(worker.process_payload(payload)) is True
    assert asyncio.run(worker.process_payload(payload)) is False
    assert parser.calls == 1
    assert len(published) == 1
    assert published[0]["job_id"] == "job-7"
    assert published[0]["service_token"] == "test-service-token"


def test_extraction_worker_rejects_unauthenticated_jobs(tmp_path: Path) -> None:
    worker = ExtractionWorker(
        Settings(
            internal_service_token="expected-token",
            uploads_dir=tmp_path / "uploads",
        ),
        state_path=tmp_path / "worker.sqlite",
        storage=_MemoryStorage(),
        parser=_CountingParser(),
    )

    with pytest.raises(PermanentExtractionTaskError, match="authentication"):
        asyncio.run(worker.process_payload({"service_token": "wrong-token"}))
