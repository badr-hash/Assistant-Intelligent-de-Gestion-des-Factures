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


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    original_auth_settings = (
        settings.secret_key,
        settings.admin_email,
        settings.admin_password_hash,
    )
    original_prediction_api_key = settings.prediction_api_key
    original_prediction_history_db_path = settings.prediction_history_db_path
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
    settings.prediction_history_db_path = tmp_path / "prediction-history.sqlite"
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)

    app = create_app()
    app.state.session_factory = TestingSessionLocal

    with TestClient(app) as test_client:
        yield test_client

    test_engine.dispose()
    settings.secret_key, settings.admin_email, settings.admin_password_hash = original_auth_settings
    settings.prediction_api_key = original_prediction_api_key
    settings.prediction_history_db_path = original_prediction_history_db_path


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
