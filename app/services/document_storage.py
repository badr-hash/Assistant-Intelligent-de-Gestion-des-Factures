from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Protocol

from minio import Minio
from minio.error import S3Error

from app.core.config import Settings


class DocumentStorageError(RuntimeError):
    pass


class DocumentStorage(Protocol):
    def validate(self, object_name: str) -> None: ...

    def put(self, object_name: str, content: bytes, content_type: str) -> None: ...

    def get(self, object_name: str) -> bytes: ...

    def delete(self, object_name: str) -> None: ...


class LocalDocumentStorage:
    def __init__(self, uploads_dir: Path):
        self.uploads_dir = uploads_dir.resolve()

    def validate(self, object_name: str) -> None:
        self._path(object_name)

    def put(self, object_name: str, content: bytes, content_type: str) -> None:
        try:
            destination = self._path(object_name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        except OSError as exc:
            raise DocumentStorageError("Could not save the invoice document.") from exc

    def get(self, object_name: str) -> bytes:
        try:
            return self._path(object_name).read_bytes()
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise DocumentStorageError("Could not read the invoice document.") from exc

    def delete(self, object_name: str) -> None:
        try:
            self._path(object_name).unlink(missing_ok=True)
        except OSError as exc:
            raise DocumentStorageError("Could not delete the invoice document.") from exc

    def _path(self, object_name: str) -> Path:
        destination = (self.uploads_dir.parent / object_name).resolve()
        try:
            destination.relative_to(self.uploads_dir)
        except ValueError as exc:
            raise ValueError("Document object name is outside the uploads directory.") from exc
        return destination


class MinioDocumentStorage:
    def __init__(self, endpoint: str, access_key: str, secret_key: str, bucket: str, secure: bool):
        self.bucket = bucket
        self.client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)

    def validate(self, object_name: str) -> None:
        path_parts = object_name.replace("\\", "/").split("/")
        if object_name.startswith("/") or any(part in {"", ".", ".."} for part in path_parts):
            raise ValueError("Document object name is invalid.")

    def put(self, object_name: str, content: bytes, content_type: str) -> None:
        try:
            self._ensure_bucket()
            self.client.put_object(
                self.bucket,
                object_name,
                BytesIO(content),
                length=len(content),
                content_type=content_type,
            )
        except S3Error as exc:
            raise DocumentStorageError("Could not save the invoice document to MinIO.") from exc

    def get(self, object_name: str) -> bytes:
        try:
            response = self.client.get_object(self.bucket, object_name)
            try:
                return response.read()
            finally:
                response.close()
                response.release_conn()
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchObject"}:
                raise FileNotFoundError(object_name) from exc
            raise DocumentStorageError("Could not read the invoice document from MinIO.") from exc

    def delete(self, object_name: str) -> None:
        try:
            self.client.remove_object(self.bucket, object_name)
        except S3Error as exc:
            raise DocumentStorageError("Could not delete the invoice document from MinIO.") from exc

    def _ensure_bucket(self) -> None:
        try:
            if not self.client.bucket_exists(self.bucket):
                self.client.make_bucket(self.bucket)
        except S3Error as exc:
            if exc.code != "BucketAlreadyOwnedByYou":
                raise DocumentStorageError("Could not prepare the MinIO invoice bucket.") from exc


def create_document_storage(settings: Settings) -> DocumentStorage:
    if settings.minio_endpoint is None:
        return LocalDocumentStorage(settings.uploads_dir)
    if not settings.minio_access_key or not settings.minio_secret_key:
        raise RuntimeError("MinIO credentials are required when MINIO_ENDPOINT is configured.")
    return MinioDocumentStorage(
        settings.minio_endpoint,
        settings.minio_access_key,
        settings.minio_secret_key,
        settings.minio_bucket,
        settings.minio_secure,
    )
