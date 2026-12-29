from __future__ import annotations

from app.services.auth import (
    SESSION_TTL_SECONDS,
    create_session_token,
    get_session_email,
    hash_password,
    safe_next_path,
    verify_password,
)


def test_password_hash_verifies_without_storing_plaintext() -> None:
    encoded_hash = hash_password("local-test-password", iterations=10_000)

    assert "local-test-password" not in encoded_hash
    assert verify_password("local-test-password", encoded_hash)
    assert not verify_password("wrong-password", encoded_hash)


def test_signed_session_expires_and_rejects_tampering() -> None:
    token = create_session_token("admin@example.com", "test-signing-key", now=100)

    assert get_session_email(token, "test-signing-key", now=101) == "admin@example.com"
    assert get_session_email(token, "test-signing-key", now=100 + SESSION_TTL_SECONDS) is None
    assert get_session_email(f"{token}x", "test-signing-key", now=101) is None


def test_safe_next_path_rejects_external_redirects() -> None:
    assert safe_next_path("/invoices?status=failed") == "/invoices?status=failed"
    assert safe_next_path("https://example.com") == "/"
    assert safe_next_path("//example.com") == "/"
    assert safe_next_path("/\\example.com") == "/"
