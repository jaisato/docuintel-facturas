"""Worker Celery: procesa documentos en segundo plano (broker Redis)."""

from __future__ import annotations

from celery import Celery

from docuintel.config import get_settings
from docuintel.db import build_session_factory
from docuintel.logging_conf import configure_logging
from docuintel.processing import run_processing

settings = get_settings()
configure_logging(settings.log_level)

celery_app = Celery(
    "docuintel",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)
celery_app.conf.update(
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_time_limit=300,
    # Al agotar el limite duro Celery mata el proceso hijo sin pasar por el
    # `except` de run_processing y el documento se quedaba en "processing" para
    # siempre. El limite blando lanza SoftTimeLimitExceeded (una Exception)
    # dentro de la tarea: el documento queda en "error" con su motivo.
    task_soft_time_limit=270,
    broker_connection_retry_on_startup=True,
)

_session_factory = None


def _get_session_factory():
    global _session_factory
    if _session_factory is None:
        _session_factory = build_session_factory(settings.database_url)
    return _session_factory


@celery_app.task(name="docuintel.process_document", bind=True, max_retries=2)
def process_document_task(self, document_id: str, file_path: str) -> None:
    run_processing(document_id, file_path, settings, _get_session_factory())
