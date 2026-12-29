"""Both storage backends keep the same keys and behave the same way. The S3 backend is
tested over real HTTP against moto's S3-compatible server, not a patched client."""

import stat
import uuid

import pytest
from tests.s3_helpers import BUCKET, s3_endpoint, s3_settings, s3_storage_for  # noqa: F401

from app.core.config import get_settings
from app.core.storage import (
    LocalFileStorage,
    S3Storage,
    Storage,
    StorageError,
    StorageUnavailableError,
    get_storage,
)


@pytest.fixture()
def s3_storage(s3_endpoint: str) -> S3Storage:  # noqa: F811
    return s3_storage_for(s3_settings(s3_endpoint, s3_key_prefix="uploads/"))


@pytest.fixture(params=["local", "s3"])
def storage(request, tmp_path) -> Storage:
    if request.param == "local":
        return LocalFileStorage(tmp_path)
    return request.getfixturevalue("s3_storage")


def test_save_read_replace_and_delete(storage: Storage) -> None:
    tenant, document = uuid.uuid4(), uuid.uuid4()
    key = storage.key_for(tenant, document, "md")
    assert key == f"{tenant}/{document}.md"
    assert not storage.exists(key)

    storage.save(key, b"hello")
    assert storage.exists(key)
    assert storage.read(key) == b"hello"
    storage.save(key, b"replaced")
    assert storage.read(key) == b"replaced"
    storage.delete(key)
    assert not storage.exists(key)
    storage.delete(key)  # deleting twice is fine


def test_a_missing_file_is_file_not_found(storage: Storage) -> None:
    with pytest.raises(FileNotFoundError):
        storage.read(storage.key_for(uuid.uuid4(), uuid.uuid4(), "pdf"))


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
def test_keys_outside_the_layout_are_rejected(storage: Storage, key: str) -> None:
    with pytest.raises(StorageError):
        storage.read(key)
    with pytest.raises(StorageError):
        storage.save(key, b"x")


def test_local_files_are_private_and_written_whole(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    tenant, document = uuid.uuid4(), uuid.uuid4()
    key = storage.key_for(tenant, document, "md")
    storage.save(key, b"hello")
    path = tmp_path / str(tenant) / f"{document}.md"
    assert path.read_bytes() == b"hello"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp files left


def test_s3_objects_use_the_same_keys_under_the_prefix(s3_storage: S3Storage) -> None:
    key = s3_storage.key_for(uuid.uuid4(), uuid.uuid4(), "txt")
    s3_storage.save(key, b"policy")
    listed = s3_storage.client.list_objects_v2(Bucket=BUCKET, Prefix="uploads/")
    assert f"uploads/{key}" in [item["Key"] for item in listed["Contents"]]


def test_another_host_reads_what_the_api_wrote(
    s3_endpoint: str,  # noqa: F811
    s3_storage: S3Storage,
) -> None:
    # The worker builds its own client from the same settings; nothing is shared on disk.
    key = s3_storage.key_for(uuid.uuid4(), uuid.uuid4(), "md")
    s3_storage.save(key, b"# Returns")
    import boto3

    other = S3Storage(
        boto3.client(
            "s3",
            endpoint_url=s3_endpoint,
            region_name="us-east-1",
            aws_access_key_id="test",
            aws_secret_access_key="test",
        ),
        BUCKET,
        "uploads/",
    )
    assert other.read(key) == b"# Returns"


def test_an_unreachable_bucket_is_an_os_error_not_a_crash() -> None:
    storage = get_storage(s3_settings("http://127.0.0.1:9", s3_region="eu-west-1"))
    key = storage.key_for(uuid.uuid4(), uuid.uuid4(), "md")
    with pytest.raises(StorageUnavailableError) as raised:
        storage.save(key, b"x")
    assert isinstance(raised.value, OSError)


def test_s3_needs_a_bucket_and_a_sane_prefix() -> None:
    settings = get_settings()
    base = settings.model_dump()
    with pytest.raises(ValueError, match="S3_BUCKET"):
        type(settings)(**{**base, "storage_backend": "s3", "s3_bucket": ""})
    with pytest.raises(ValueError, match="S3_KEY_PREFIX"):
        type(settings)(**{**base, "s3_key_prefix": "../escape"})
