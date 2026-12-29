from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    app_name: str = "InvoiceFlow"
    environment: str = "development"
    secret_key: str | None = None
    admin_email: str | None = None
    admin_password_hash: str | None = None
    database_url: str = "postgresql+psycopg://invoiceflow:invoiceflow@db:5432/invoiceflow"
    uploads_dir: Path = BASE_DIR / "uploads"
    max_upload_size_mb: int = 20
    prediction_api_key: str | None = None
    prediction_history_db_path: Path = BASE_DIR / "data" / "prediction_history.sqlite"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def auth_configured(self) -> bool:
        from app.services.auth import is_password_hash_valid

        return bool(
            self.secret_key
            and len(self.secret_key) >= 32
            and not self.secret_key.casefold().startswith("replace-with-")
            and self.admin_email
            and is_password_hash_valid(self.admin_password_hash)
        )

    @property
    def prediction_api_key_configured(self) -> bool:
        return bool(
            self.prediction_api_key
            and len(self.prediction_api_key) >= 32
            and not self.prediction_api_key.casefold().startswith("replace-with-")
        )


settings = Settings()
