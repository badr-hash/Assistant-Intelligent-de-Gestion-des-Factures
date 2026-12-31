from __future__ import annotations

from fastapi.testclient import TestClient

from services.assistant.service import AssistantAnswer, InvoiceCitation
from services.assistant import main as assistant_main


def test_assistant_service_requires_internal_token_and_returns_citations(
    client,
    monkeypatch,
) -> None:
    def fake_answer(_self, _question: str) -> AssistantAnswer:
        return AssistantAnswer(
            text="Invoice found.",
            citations=[InvoiceCitation(id=42, vendor_name="Northwind", invoice_number="NW-42")],
        )

    monkeypatch.setattr(assistant_main.InvoiceAssistantService, "answer", fake_answer)
    assistant_client = TestClient(assistant_main.app)

    unauthorized = assistant_client.post("/chat", json={"question": "Find invoice NW-42"})
    assert unauthorized.status_code == 401

    response = assistant_client.post(
        "/chat",
        headers={"X-Service-Token": "test-only-internal-service-token-0123456789"},
        json={"question": "Find invoice NW-42"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "text": "Invoice found.",
        "citations": [
            {"id": 42, "vendor_name": "Northwind", "invoice_number": "NW-42"}
        ],
    }
    assert assistant_client.get("/health").json() == {"status": "ok"}
    assert assistant_client.get("/metrics").status_code == 200
