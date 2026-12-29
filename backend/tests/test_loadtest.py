from pathlib import Path

import pytest

from app.core.config import get_settings
from loadtest.config import LoadConfigError, LoadTargets, check_targets


def test_load_targets_never_point_at_dev_test_or_eval_data(tmp_path: Path) -> None:
    settings = get_settings().model_copy(
        update={
            "database_url": "postgresql+psycopg://u:p@localhost:54320/supportdesk",
            "test_database_url": "postgresql+psycopg://u:p@localhost:54320/supportdesk_test",
            "redis_url": "redis://localhost:6379/0",
            "celery_broker_url": "redis://localhost:6379/1",
            "celery_result_backend": "redis://localhost:6379/2",
            "test_redis_url": "redis://localhost:6379/15",
        }
    )
    good = LoadTargets(
        "postgresql+psycopg://u:p@localhost:54320/supportdesk_load",
        "redis://localhost:6379/13",
        tmp_path,
    )
    check_targets(good, settings)
    for name in ("supportdesk", "supportdesk_test", "supportdesk_eval", "evaluation"):
        with pytest.raises(LoadConfigError):
            check_targets(
                LoadTargets(
                    f"postgresql+psycopg://u:p@localhost:54320/{name}",
                    good.redis_url,
                    tmp_path,
                ),
                settings,
            )
    with pytest.raises(LoadConfigError):
        check_targets(
            LoadTargets(good.database_url, "redis://localhost:6379/0", tmp_path),
            settings,
        )
