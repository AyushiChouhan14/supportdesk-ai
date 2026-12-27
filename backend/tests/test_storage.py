import stat
import uuid

import pytest

from app.core.storage import LocalFileStorage, StorageError


def test_files_are_stored_by_tenant_and_document_id(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    tenant, document = uuid.uuid4(), uuid.uuid4()
    key = storage.key_for(tenant, document, "md")
    assert key == f"{tenant}/{document}.md"

    storage.save(key, b"hello")
    path = tmp_path / str(tenant) / f"{document}.md"
    assert path.read_bytes() == b"hello"
    assert storage.read(key) == b"hello"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp files left

    storage.save(key, b"replaced")
    assert storage.read(key) == b"replaced"
    storage.delete(key)
    assert not storage.exists(key)
    storage.delete(key)  # deleting twice is fine


@pytest.mark.parametrize(
    "key",
    [
        "../secret.md",
        f"{uuid.uuid4()}/../../etc/passwd",
        f"/{uuid.uuid4()}/{uuid.uuid4()}.md",
        f"{uuid.uuid4()}/{uuid.uuid4()}.exe",
        f"{uuid.uuid4()}/user-chosen-name.md",
    ],
)
def test_keys_outside_the_layout_are_rejected(tmp_path, key) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(StorageError):
        storage.read(key)
    with pytest.raises(StorageError):
        storage.save(key, b"x")
