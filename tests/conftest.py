from __future__ import annotations

from pathlib import Path
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.main import create_app
from app.services.auth import hash_password


class _FakeExtractionPublisher:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []

    async def publish_invoice(
        self,
        invoice_id: int,
        job_id: str,
        object_name: str,
        file_name: str,
        content_type: str,
    ) -> None:
        self.messages.append(
            {
                "invoice_id": invoice_id,
                "job_id": job_id,
                "object_name": object_name,
                "file_name": file_name,
                "content_type": content_type,
            }
        )


class _FakeExtractionResponse:
    def __init__(self, status_code: int, payload: dict[str, object]):
        self.status_code = status_code
        self.is_error = status_code >= 400
        self._payload = payload

    def json(self) -> dict[str, object]:
        return self._payload


def _fake_extraction_request(
    method: str,
    url: str,
    json: dict[str, object] | None = None,
    **_kwargs: object,
) -> _FakeExtractionResponse:
    if method == "POST" and url.endswith("/api/predict/ocr-quality"):
        return _FakeExtractionResponse(
            200,
            {
                "prediction": "extractable",
                "probability_extractable": 0.9,
                "prediction_id": 1,
                "model_version": "test-model",
            },
        )
    if method == "POST" and "/api/predictions/" in url:
        prediction_id = url.split("/api/predictions/")[1].split("/")[0]
        if prediction_id == "404":
            return _FakeExtractionResponse(404, {"detail": "Prediction not found."})
        return _FakeExtractionResponse(200, {"status": "labeled"})
    if method == "GET" and url.endswith("/api/monitoring/model-quality"):
        return _FakeExtractionResponse(
            200,
            {"labeled_prediction_count": 1, "metrics": {"accuracy": 1.0}},
        )
    raise AssertionError(f"Unexpected extraction request: {method} {url} {json}")


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    original_auth_settings = (
        settings.secret_key,
        settings.admin_email,
        settings.admin_password_hash,
    )
    original_prediction_api_key = settings.prediction_api_key
    original_internal_service_token = settings.internal_service_token
    original_extraction_service_url = settings.extraction_service_url
    db_path = tmp_path / "test.db"
    test_engine = create_engine(f"sqlite+pysqlite:///{db_path}", future=True)
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)

    Base.metadata.create_all(test_engine)

    settings.database_url = f"sqlite+pysqlite:///{db_path}"
    settings.uploads_dir = tmp_path / "uploads"
    settings.max_upload_size_mb = 5
    settings.secret_key = "test-only-signing-key-with-at-least-32-chars"
    settings.admin_email = "admin@example.com"
    settings.admin_password_hash = hash_password("test-password", iterations=10_000)
    settings.prediction_api_key = "test-only-prediction-api-key-0123456789"
    settings.internal_service_token = "test-only-internal-service-token-0123456789"
    settings.extraction_service_url = "http://extraction:8000"
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)

    app = create_app()
    app.state.session_factory = TestingSessionLocal
    app.state.extraction_publisher = _FakeExtractionPublisher()
    monkeypatch.setattr("app.routes.web.httpx.request", _fake_extraction_request)

    with TestClient(app) as test_client:
        yield test_client

    test_engine.dispose()
    settings.secret_key, settings.admin_email, settings.admin_password_hash = original_auth_settings
    settings.prediction_api_key = original_prediction_api_key
    settings.internal_service_token = original_internal_service_token
    settings.extraction_service_url = original_extraction_service_url


@pytest.fixture
def authenticated_client(client: TestClient) -> TestClient:
    login_page = client.get("/login")
    csrf_token_match = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text)
    assert csrf_token_match is not None
    response = client.post(
        "/login",
        data={
            "email": "admin@example.com",
            "password": "test-password",
            "csrf_token": csrf_token_match.group(1),
            "next": "/",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    dashboard = client.get("/")
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', dashboard.text)
    assert csrf_token is not None
    client.headers.update({"X-CSRF-Token": csrf_token.group(1)})
    return client
