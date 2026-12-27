import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.workers.celery_app import celery_app, ping


def test_secrets_are_masked_in_repr() -> None:
    settings = get_settings()
    secret = settings.secret_key.get_secret_value()
    assert secret
    assert secret not in repr(settings)
    assert secret not in str(settings.model_dump())


def test_secret_key_has_no_default(monkeypatch) -> None:
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="secret_key"):
        Settings(
            _env_file=None,
            database_url="x",
            redis_url="x",
            celery_broker_url="x",
            celery_result_backend="x",
        )


def test_celery_ping_task_runs_and_uses_utc() -> None:
    assert ping.apply().get() == "pong"
    assert celery_app.conf.enable_utc is True
    assert celery_app.conf.timezone == "UTC"
