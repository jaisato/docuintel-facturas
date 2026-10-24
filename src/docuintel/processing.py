"""Orquestacion del procesado: sincrono (tests/dev) o via Celery (produccion)."""

from __future__ import annotations

import logging
from pathlib import Path

from docuintel.config import Settings
from docuintel.db import Document
from docuintel.pipeline import process_document

logger = logging.getLogger(__name__)


def run_processing(document_id: str, file_path: str, settings: Settings, session_factory) -> None:
    """Nucleo del procesado: usado tanto por el worker Celery como en modo sincrono."""
    with session_factory() as session:
        doc = session.get(Document, document_id)
        if doc is None:
            logger.error("Documento %s no encontrado", document_id)
            return
        doc.status = "processing"
        session.commit()
        try:
            content = Path(file_path).read_bytes()
            result = process_document(
                doc.filename,
                content,
                min_pdf_text_chars=settings.min_pdf_text_chars,
                ocr_language=settings.ocr_language,
                max_ocr_pages=settings.max_ocr_pages,
            )
            doc.fields = result["fields"]
            doc.validation = result["validation"]
            doc.confidence = result["confidence"]
            doc.status = "needs_review" if result.get("needs_review") else "done"
            doc.error = None
        except Exception as exc:  # noqa: BLE001 - el worker no debe morir
            logger.exception("Error procesando %s", document_id)
            doc.status = "error"
            doc.error = str(exc)
        session.commit()


def enqueue(document_id: str, file_path: str, settings: Settings, session_factory) -> str:
    """Encola el procesado (Celery) o lo ejecuta inline segun configuracion."""
    if settings.sync_processing:
        run_processing(document_id, file_path, settings, session_factory)
        return "sync"
    from docuintel.tasks import process_document_task  # import perezoso (exige celery)

    process_document_task.delay(document_id, file_path)
    return "queued"
