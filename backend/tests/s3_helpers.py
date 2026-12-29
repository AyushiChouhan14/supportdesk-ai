"""An S3-compatible server over real HTTP (moto), for the S3 storage backend."""

from collections.abc import Iterator

import pytest
from moto.server import ThreadedMotoServer
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.core.storage import S3Storage, get_storage

BUCKET = "supportdesk-test-uploads"


@pytest.fixture(scope="module")
def s3_endpoint() -> Iterator[str]:
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.stop()


def s3_settings(endpoint: str, **overrides) -> Settings:
    return get_settings().model_copy(
        update={
            "storage_backend": "s3",
            "s3_bucket": BUCKET,
            "s3_endpoint_url": endpoint,
            "s3_region": "us-east-1",
            "s3_access_key_id": SecretStr("test"),
            "s3_secret_access_key": SecretStr("test"),
            "s3_force_path_style": True,
            **overrides,
        }
    )


def s3_storage_for(settings: Settings) -> S3Storage:
    storage = get_storage(settings)
    assert isinstance(storage, S3Storage)
    try:
        storage.client.create_bucket(Bucket=BUCKET)
    except storage.client.exceptions.BucketAlreadyOwnedByYou:
        pass
    return storage
