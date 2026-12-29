"""Uploaded document files, on local disk or in an S3-compatible bucket.

Key layout: ``<tenant_id>/<document_id>.<ext>``. The client's filename is never used in
a key. The API writes files and the Celery worker reads them: with ``local`` both must
see the same UPLOAD_DIR (same machine or a shared volume); with ``s3`` they can run on
separate hosts.

Errors: a missing file raises FileNotFoundError, a malformed key StorageError, and a
backend that can't be reached StorageUnavailableError (an OSError, like disk errors).
The methods block; async code calls them through ``anyio.to_thread``.
"""

import os
import re
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings

S3Client = Any

_KEY = re.compile(r"^[0-9a-f-]{36}/[0-9a-f-]{36}\.(pdf|md|txt)$")


class StorageError(RuntimeError):
    pass


class StorageUnavailableError(OSError):
    """The storage backend failed or couldn't be reached."""


def key_for(tenant_id: uuid.UUID, document_id: uuid.UUID, extension: str) -> str:
    return f"{tenant_id}/{document_id}.{extension}"


def _checked(key: str) -> str:
    if not _KEY.fullmatch(key):
        raise StorageError("Invalid storage key")
    return key


class Storage(Protocol):
    @staticmethod
    def key_for(tenant_id: uuid.UUID, document_id: uuid.UUID, extension: str) -> str: ...
    def save(self, key: str, data: bytes) -> None: ...
    def read(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...


class LocalFileStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    key_for = staticmethod(key_for)

    def _path(self, key: str) -> Path:
        path = (self.root / _checked(key)).resolve()
        if not path.is_relative_to(self.root):
            raise StorageError("Invalid storage key")
        return path

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Write to a temp file in the same directory, then rename, so a reader never sees
        # a half-written file.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def read(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class S3Storage:
    """An S3-compatible bucket (AWS S3, Cloudflare R2, Supabase Storage, Backblaze B2...).
    A PUT replaces the object whole, so a reader never sees a half-written file."""

    def __init__(self, client: S3Client, bucket: str, prefix: str = "") -> None:
        self.client = client
        self.bucket = bucket
        self.prefix = prefix

    key_for = staticmethod(key_for)

    def _object(self, key: str) -> str:
        return self.prefix + _checked(key)

    def _call(self, method: str, key: str, **kwargs: Any) -> Any:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return getattr(self.client, method)(Bucket=self.bucket, Key=self._object(key), **kwargs)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("NoSuchKey", "404", "NotFound"):
                raise FileNotFoundError(key) from exc
            raise StorageUnavailableError(f"Storage request failed ({code or 'error'})") from exc
        except BotoCoreError as exc:
            raise StorageUnavailableError(f"Storage unreachable ({type(exc).__name__})") from exc

    def save(self, key: str, data: bytes) -> None:
        self._call("put_object", key, Body=data, ContentLength=len(data))

    def read(self, key: str) -> bytes:
        body = self._call("get_object", key)["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def exists(self, key: str) -> bool:
        try:
            self._call("head_object", key)
        except FileNotFoundError:
            return False
        return True

    def delete(self, key: str) -> None:
        # Deleting a missing object succeeds, like unlink(missing_ok=True).
        self._call("delete_object", key)


_clients: dict[tuple[Any, ...], S3Client] = {}
_clients_lock = threading.Lock()


def _s3_client(settings: Settings) -> S3Client:
    """One client per process and configuration: building one takes tens of milliseconds."""
    import boto3
    from botocore.config import Config

    access = settings.s3_access_key_id
    secret = settings.s3_secret_access_key
    cache_key = (
        settings.s3_endpoint_url,
        settings.s3_region,
        settings.s3_force_path_style,
        access.get_secret_value() if access else None,
        secret.get_secret_value() if secret else None,
    )
    with _clients_lock:
        if cache_key not in _clients:
            _clients[cache_key] = boto3.client(
                "s3",
                endpoint_url=settings.s3_endpoint_url,
                region_name=settings.s3_region,
                aws_access_key_id=access.get_secret_value() if access else None,
                aws_secret_access_key=secret.get_secret_value() if secret else None,
                config=Config(
                    connect_timeout=5,
                    read_timeout=30,
                    retries={"max_attempts": 3, "mode": "standard"},
                    s3={"addressing_style": "path" if settings.s3_force_path_style else "auto"},
                    # Several S3-compatible providers reject the newer default checksums.
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                ),
            )
        return _clients[cache_key]


def get_storage(settings: Settings) -> Storage:
    if settings.storage_backend == "s3":
        assert settings.s3_bucket
        return S3Storage(_s3_client(settings), settings.s3_bucket, settings.s3_key_prefix)
    return LocalFileStorage(settings.upload_dir)
