from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import urlsplit


PASSWORD_HASH_ITERATIONS = 600_000
SESSION_TTL_SECONDS = 8 * 60 * 60
SESSION_COOKIE_NAME = "invoiceflow_session"
CSRF_COOKIE_NAME = "invoiceflow_csrf"


def _encode_urlsafe(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode_urlsafe(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def hash_password(password: str, iterations: int = PASSWORD_HASH_ITERATIONS) -> str:
    if not password:
        raise ValueError("Password cannot be empty.")
    if not 10_000 <= iterations <= 2_000_000:
        raise ValueError("PBKDF2 iteration count must be between 10,000 and 2,000,000.")

    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_encode_urlsafe(salt)}${_encode_urlsafe(digest)}"


def is_password_hash_valid(encoded_hash: str | None) -> bool:
    if not encoded_hash:
        return False
    try:
        algorithm, iteration_text, salt_text, digest_text = encoded_hash.split("$")
        iterations = int(iteration_text)
        salt = _decode_urlsafe(salt_text)
        digest = _decode_urlsafe(digest_text)
    except (TypeError, ValueError):
        return False
    return (
        algorithm == "pbkdf2_sha256"
        and 10_000 <= iterations <= 2_000_000
        and len(salt) == 16
        and len(digest) == 32
    )


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        algorithm, iteration_text, salt_text, digest_text = encoded_hash.split("$")
        iterations = int(iteration_text)
        if algorithm != "pbkdf2_sha256" or not 10_000 <= iterations <= 2_000_000:
            raise ValueError("Unsupported or unsafe password hash parameters.")
        salt = _decode_urlsafe(salt_text)
        expected_digest = _decode_urlsafe(digest_text)
    except (AttributeError, TypeError) as exc:
        raise ValueError("Invalid ADMIN_PASSWORD_HASH format.") from exc

    actual_digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual_digest, expected_digest)


def verify_admin_credentials(
    email: str,
    password: str,
    admin_email: str,
    password_hash: str,
) -> bool:
    email_matches = hmac.compare_digest(
        email.strip().casefold().encode("utf-8"),
        admin_email.strip().casefold().encode("utf-8"),
    )
    password_matches = verify_password(password, password_hash)
    return email_matches and password_matches


def create_session_token(email: str, secret_key: str, now: int | None = None) -> str:
    expires_at = (int(time.time()) if now is None else now) + SESSION_TTL_SECONDS
    encoded_payload = _encode_urlsafe(f"{email.casefold()}:{expires_at}".encode("utf-8"))
    signature = hmac.new(secret_key.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256)
    return f"{encoded_payload}.{signature.hexdigest()}"


def get_session_email(token: str | None, secret_key: str | None, now: int | None = None) -> str | None:
    if not token or not secret_key:
        return None
    try:
        encoded_payload, provided_signature = token.split(".", 1)
        expected_signature = hmac.new(
            secret_key.encode("utf-8"),
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(provided_signature, expected_signature):
            return None
        decoded_payload = _decode_urlsafe(encoded_payload).decode("utf-8")
        email, expires_text = decoded_payload.rsplit(":", 1)
        expires_at = int(expires_text)
    except (UnicodeDecodeError, ValueError):
        return None

    current_time = int(time.time()) if now is None else now
    if expires_at <= current_time:
        return None
    return email


def safe_next_path(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if "\r" in value or "\n" in value:
        return "/"
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return "/"
    return value
