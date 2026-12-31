from __future__ import annotations

import re

from app.core.config import settings

def test_dashboard_route(authenticated_client) -> None:
    response = authenticated_client.get("/")
    assert response.status_code == 200
    assert "InvoiceFlow" in response.text
    assert "Invoice dashboard" in response.text
    assert "Uploads this week" in response.text
    assert "Parse status" in response.text
    assert "Recent activity" in response.text


def test_upload_page_route(authenticated_client) -> None:
    response = authenticated_client.get("/upload")
    assert response.status_code == 200
    assert "Upload Invoice" in response.text


def test_login_page_route(client) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert "Welcome back" in response.text
    assert 'type="email"' in response.text
    assert 'type="password"' in response.text
    assert 'action="/login" method="post"' in response.text


def test_login_explains_missing_auth_configuration(client) -> None:
    original = (settings.secret_key, settings.admin_email, settings.admin_password_hash)
    try:
        settings.secret_key = None
        settings.admin_email = None
        settings.admin_password_hash = None
        response = client.get("/login")
    finally:
        settings.secret_key, settings.admin_email, settings.admin_password_hash = original

    assert response.status_code == 200
    assert "Sign-in is not configured" in response.text
    assert "disabled" in response.text


def test_login_redirects_after_valid_credentials(client) -> None:
    login_page = client.get("/login")
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)
    response = client.post(
        "/login",
        data={
            "email": "admin@example.com",
            "password": "test-password",
            "csrf_token": csrf_token,
            "next": "/invoices",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/invoices"
    assert "invoiceflow_session" in client.cookies
    assert client.get("/invoices").status_code == 200


def test_login_csrf_token_survives_repeated_page_loads(client) -> None:
    first_page = client.get("/login")
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', first_page.text).group(1)
    client.get("/login?next=/favicon.ico")

    response = client.post(
        "/login",
        data={
            "email": "admin@example.com",
            "password": "test-password",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_invalid_credentials_do_not_create_session(client) -> None:
    login_page = client.get("/login")
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)
    response = client.post(
        "/login",
        data={
            "email": "admin@example.com",
            "password": "wrong-password",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 401
    assert "Invalid email or password" in response.text
    assert "invoiceflow_session" not in client.cookies


def test_dashboard_redirects_when_not_authenticated(client) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?next=")


def test_logout_clears_session(authenticated_client) -> None:
    page = authenticated_client.get("/")
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    response = authenticated_client.post(
        "/logout",
        data={"csrf_token": csrf_token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "invoiceflow_session" not in authenticated_client.cookies
    assert authenticated_client.get("/", follow_redirects=False).status_code == 303


def test_invoice_list_route(authenticated_client) -> None:
    response = authenticated_client.get("/invoices")
    assert response.status_code == 200
    assert "Invoices" in response.text


def test_ocr_quality_prediction_route(client) -> None:
    response = client.post(
        "/api/predict/ocr-quality",
        headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
        json={
            "text_char_count": 1200,
            "word_count": 180,
            "numeric_token_count": 25,
            "field_hit_count": 8,
            "line_count": 40,
        },
    )
    assert response.status_code == 200
    assert response.json()["prediction"] in {"extractable", "needs_review"}
    assert response.json()["prediction_id"] > 0
    assert response.json()["model_version"]


def test_ocr_quality_prediction_requires_api_key(client) -> None:
    response = client.post(
        "/api/predict/ocr-quality",
        json={
            "text_char_count": 1200,
            "word_count": 180,
            "numeric_token_count": 25,
            "field_hit_count": 8,
            "line_count": 40,
        },
    )
    assert response.status_code == 401


def test_ocr_quality_prediction_requires_configured_key(client) -> None:
    original_key = settings.prediction_api_key
    try:
        settings.prediction_api_key = None
        response = client.post(
            "/api/predict/ocr-quality",
            headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
            json={
                "text_char_count": 1200,
                "word_count": 180,
                "numeric_token_count": 25,
                "field_hit_count": 8,
                "line_count": 40,
            },
        )
    finally:
        settings.prediction_api_key = original_key

    assert response.status_code == 503


def test_prediction_route_forwards_to_authenticated_extraction_service(client, monkeypatch) -> None:
    from app.routes import web

    captured: dict[str, object] = {}

    class _Response:
        status_code = 200
        is_error = False

        @staticmethod
        def json() -> dict[str, object]:
            return {
                "prediction": "extractable",
                "probability_extractable": 0.9,
                "prediction_id": 12,
                "model_version": "test-model",
            }

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return _Response()

    monkeypatch.setattr(web.httpx, "request", fake_request)
    response = client.post(
        "/api/predict/ocr-quality",
        headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
        json={
            "text_char_count": 1200,
            "word_count": 180,
            "numeric_token_count": 25,
            "field_hit_count": 8,
            "line_count": 40,
        },
    )

    assert response.status_code == 200
    assert captured["method"] == "POST"
    assert captured["url"] == "http://extraction:8000/api/predict/ocr-quality"
    assert captured["headers"] == {
        "X-Service-Token": "test-only-internal-service-token-0123456789"
    }
    assert captured["json"]["word_count"] == 180


def test_prediction_route_requires_internal_service_token(client) -> None:
    original_token = settings.internal_service_token
    try:
        settings.internal_service_token = None
        response = client.post(
            "/api/predict/ocr-quality",
            headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
            json={
                "text_char_count": 1200,
                "word_count": 180,
                "numeric_token_count": 25,
                "field_hit_count": 8,
                "line_count": 40,
            },
        )
    finally:
        settings.internal_service_token = original_token

    assert response.status_code == 503


def test_prediction_feedback_updates_quality_report(client) -> None:
    prediction = client.post(
        "/api/predict/ocr-quality",
        headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
        json={
            "text_char_count": 1200,
            "word_count": 180,
            "numeric_token_count": 25,
            "field_hit_count": 8,
            "line_count": 40,
        },
    )
    prediction_id = prediction.json()["prediction_id"]

    feedback = client.post(
        f"/api/predictions/{prediction_id}/feedback",
        headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
        json={"actual_label": prediction.json()["prediction"]},
    )
    report = client.get(
        "/api/monitoring/model-quality",
        headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
    )

    assert feedback.status_code == 200
    assert report.status_code == 200
    assert report.json()["labeled_prediction_count"] == 1
    assert report.json()["metrics"]["accuracy"] == 1.0


def test_prediction_feedback_returns_not_found(client) -> None:
    response = client.post(
        "/api/predictions/404/feedback",
        headers={"X-API-Key": "test-only-prediction-api-key-0123456789"},
        json={"actual_label": "extractable"},
    )
    assert response.status_code == 404


def test_metrics_route(client) -> None:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "invoiceflow_uploads_total" in response.text


def test_health_route_checks_database_without_authentication(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
