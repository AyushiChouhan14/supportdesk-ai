from typing import Any

from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging

from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()

DOCUMENTS_QUEUE = "documents"
DEMO_RESET_TASK = "supportdesk.demo.reset"

celery_app = Celery(
    "supportdesk",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    enable_utc=True,
    timezone="UTC",
    # Ingestion is slow and CPU-bound; don't let one worker hoard queued documents.
    worker_prefetch_multiplier=1,
    result_expires=24 * 60 * 60,
    # Its own queue, so it can be scaled separately and never blocks quick tasks.
    task_routes={"supportdesk.documents.ingest": {"queue": DOCUMENTS_QUEUE}},
)
if settings.demo_mode:
    # 03:00 India time, when the demo is quietest. Run `celery beat` to send it.
    celery_app.conf.beat_schedule = {
        "reset-demo-data": {"task": DEMO_RESET_TASK, "schedule": crontab(hour=21, minute=30)}
    }


@setup_logging.connect
def _configure_worker_logging(**_: Any) -> None:
    configure_logging(settings.log_level)


@celery_app.task(name="supportdesk.ping")
def ping() -> str:
    return "pong"
