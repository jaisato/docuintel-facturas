"""Orquestacion del procesado: sincrono (tests/dev) o via Celery (produccion)."""

from __future__ import annotations

import logging
from pathlib import Path

from docuintel.config import Settings
from docuintel.db import Document
from docuintel.ocr import UnsupportedFormatError
from docuintel.pipeline import process_document

logger = logging.getLogger(__name__)

# Errores esperables por nombre de clase (sin importar pypdf/PIL/celery aqui).
_KNOWN_ERRORS = {
    "PdfReadError": "PDF ilegible o danado",
    "PdfStreamError": "PDF ilegible o danado",
    # pypdf corta asi un PDF roto u hostil (xref que declara mas entradas de las que
    # caben, bucles, limites de descompresion); no hereda de PdfReadError.
    "LimitReachedError": "PDF ilegible o danado",
    "EmptyFileError": "PDF vacio",
    "FileNotDecryptedError": "PDF cifrado: no se puede extraer el texto",
    "UnidentifiedImageError": "Imagen ilegible o en un formato no reconocido",
    "DecompressionBombError": "Imagen demasiado grande",
    "SoftTimeLimitExceeded": "Tiempo de procesado agotado",
    "TimeLimitExceeded": "Tiempo de procesado agotado",
    "WorkerLostError": "El procesado se interrumpio de forma inesperada",
    "TesseractNotFoundError": "OCR no disponible en el servidor",
    "TesseractTimeoutError": "Tiempo de procesado agotado",
    "PDFPopplerTimeoutError": "Tiempo de procesado agotado",
    # pdf2image (pdfinfo). Un PDF que pypdf recompone (p. ej. sin /Root en el trailer)
    # pero que poppler no puede abrir llega al OCR sin texto y pdfinfo no da sus
    # paginas: es el PDF del cliente el que esta danado, no un fallo del servidor.
    "PDFPageCountError": "PDF ilegible o danado",
    "PDFSyntaxError": "PDF ilegible o danado",
    "PDFInfoNotInstalledError": "OCR no disponible en el servidor",
}


def public_error(exc: BaseException) -> str:
    """Mensaje de error apto para el cliente.

    `doc.error` se devuelve tal cual en GET /documents: con str(exc) el cliente
    veia rutas del servidor, nombres de fichero internos o detalles de las
    librerias. El detalle completo sigue en el log (logger.exception).
    """
    if isinstance(exc, UnsupportedFormatError):
        return str(exc)
    for cls in type(exc).__mro__:
        if cls.__name__ in _KNOWN_ERRORS:
            return _KNOWN_ERRORS[cls.__name__]
    return "Error interno procesando el documento"


def discard_upload(file_path: str) -> None:
    try:
        Path(file_path).unlink(missing_ok=True)
    except OSError:
        logger.warning("No se pudo borrar el fichero subido %s", file_path, exc_info=True)


def run_processing(document_id: str, file_path: str, settings: Settings, session_factory) -> None:
    """Nucleo del procesado: usado tanto por el worker Celery como en modo sincrono."""
    with session_factory() as session:
        doc = session.get(Document, document_id)
        if doc is None:
            logger.error("Documento %s no encontrado", document_id)
            return
        if doc.status in {"done", "needs_review", "error"} and not Path(file_path).exists():
            # Entrega repetida de un documento ya terminado cuyo fichero ya se borro
            # (acks_late: el worker perdio el broker entre el commit y el ack).
            # Reprocesarlo solo lo dejaria en "error" por el fichero ausente.
            logger.info("Documento %s ya procesado; entrega repetida ignorada", document_id)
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
                max_pdf_pages=settings.max_pdf_pages,
            )
            doc.fields = result["fields"]
            doc.validation = result["validation"]
            doc.confidence = result["confidence"]
            doc.status = "needs_review" if result.get("needs_review") else "done"
            doc.error = None
        except Exception as exc:  # noqa: BLE001 - el worker no debe morir
            logger.exception("Error procesando %s", document_id)
            doc.status = "error"
            doc.error = public_error(exc)
        session.commit()
    # Solo tras confirmar el resultado: si el worker muere antes (acks_late), la
    # tarea se reentrega y el fichero tiene que seguir ahi.
    if settings.delete_uploads_after_processing:
        discard_upload(file_path)


def mark_interrupted(
    document_id: str, file_path: str, settings: Settings, session_factory, exc: BaseException
) -> bool:
    """Deja en "error" un documento cuyo procesado no llego a terminar.

    Cubre lo que el `except` de run_processing no ve: el proceso hijo del worker
    muere (OOM con un PDF o una imagen enormes, SIGKILL) o agota el limite duro de
    Celery. Sin esto el documento se quedaba en "processing" para siempre y su
    fichero en disco. Devuelve si cambio el estado.
    """
    with session_factory() as session:
        doc = session.get(Document, document_id)
        if doc is None or doc.status not in {"pending", "processing"}:
            return False
        logger.error("Procesado de %s interrumpido: %r", document_id, exc)
        doc.status = "error"
        doc.error = public_error(exc)
        session.commit()
    if settings.delete_uploads_after_processing:
        discard_upload(file_path)
    return True


def enqueue(document_id: str, file_path: str, settings: Settings, session_factory) -> str:
    """Encola el procesado (Celery) o lo ejecuta inline segun configuracion."""
    if settings.sync_processing:
        run_processing(document_id, file_path, settings, session_factory)
        return "sync"
    from docuintel.tasks import process_document_task  # import perezoso (exige celery)

    process_document_task.delay(document_id, file_path)
    return "queued"
