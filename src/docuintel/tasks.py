"""Worker Celery: procesa documentos en segundo plano (broker Redis)."""

from __future__ import annotations

import logging

from celery import Celery
from celery.signals import task_failure
from sqlalchemy.exc import OperationalError

from docuintel.config import get_settings
from docuintel.db import build_session_factory
from docuintel.logging_conf import configure_logging
from docuintel.processing import mark_interrupted, run_processing

logger = logging.getLogger(__name__)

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


TASK_NAME = "docuintel.process_document"


# max_retries estaba declarado, pero nada reintentaba: run_processing captura los
# fallos del documento y lo deja en "error", y lo unico que sale de el es un fallo
# de la BD (Postgres reiniciandose, p. ej. al recrearlo un despliegue con una imagen
# nueva). Sin reintento la tarea fallaba y la senal task_failure tampoco llegaba a
# la BD: el documento se quedaba en "pending" o "processing" y su fichero en disco.
# Se reintenta con espera creciente; agotados los reintentos, task_failure lo marca.
# Sin retry_jitter=False Celery sortea cada espera entre cero y su tope: los dos
# reintentos podian salir seguidos, antes de que Postgres volviera. Asi son 5 y 10 s.
@celery_app.task(
    name=TASK_NAME,
    bind=True,
    max_retries=2,
    autoretry_for=(OperationalError,),
    retry_backoff=5,
    retry_backoff_max=60,
    retry_jitter=False,
)
def process_document_task(self, document_id: str, file_path: str) -> None:
    run_processing(document_id, file_path, settings, _get_session_factory())


@task_failure.connect
def mark_document_failed(sender=None, exception=None, args=None, kwargs=None, **_) -> None:
    """Un documento cuyo procesado muere sin pasar por run_processing queda en "error".

    Celery envia task_failure desde el proceso principal del worker cuando el hijo
    que ejecutaba la tarea muere (WorkerLostError: OOM, SIGKILL) y, desde la 5.7,
    tambien al agotar el limite duro (TimeLimitExceeded). Se usa un engine propio
    y se cierra al terminar: guardarlo en `_session_factory` del proceso principal
    lo heredarian, con sus conexiones abiertas, los hijos que Celery crea despues
    por fork para sustituir al que murio.
    """
    if getattr(sender, "name", None) != TASK_NAME:
        return
    params = list(args or ())
    kwargs = kwargs or {}
    document_id = params[0] if params else kwargs.get("document_id")
    file_path = params[1] if len(params) > 1 else kwargs.get("file_path")
    if not document_id or not file_path:
        return
    session_factory = build_session_factory(settings.database_url)
    try:
        mark_interrupted(document_id, file_path, settings, session_factory, exception)
    except Exception:  # noqa: BLE001 - un fallo aqui no debe tumbar el worker
        logger.exception("No se pudo marcar como fallido el documento %s", document_id)
    finally:
        session_factory.kw["bind"].dispose()
