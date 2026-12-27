"""Uploaded document files on local disk.

Layout: ``<UPLOAD_DIR>/<tenant_id>/<document_id>.<ext>``. The client's filename is never
used in a path. The API writes files and the Celery worker reads them, so both processes
must see the same UPLOAD_DIR (same machine, or a shared volume in deployment).
"""

import os
import re
import tempfile
import uuid
from pathlib import Path

from app.core.config import Settings

_KEY = re.compile(r"^[0-9a-f-]{36}/[0-9a-f-]{36}\.(pdf|md|txt)$")


class StorageError(RuntimeError):
    pass


class LocalFileStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    @staticmethod
    def key_for(tenant_id: uuid.UUID, document_id: uuid.UUID, extension: str) -> str:
        return f"{tenant_id}/{document_id}.{extension}"

    def _path(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise StorageError("Invalid storage key")
        path = (self.root / key).resolve()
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


def get_storage(settings: Settings) -> LocalFileStorage:
    return LocalFileStorage(settings.upload_dir)
