"""API HTTP: subida de documentos y consulta de resultados de extraccion."""

from __future__ import annotations

import hmac
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from docuintel import __version__
from docuintel.config import Settings, get_settings
from docuintel.db import Document, build_session_factory
from docuintel.logging_conf import configure_logging
from docuintel.ocr import SUPPORTED_EXTENSIONS
from docuintel.processing import discard_upload, enqueue

logger = logging.getLogger(__name__)


def _key_matches(received: str, expected: str) -> bool:
    """Compara la API key recibida con la esperada, en bytes y en tiempo constante.

    Starlette decodifica las cabeceras como latin-1, asi que una clave con caracteres
    no ASCII enviada en UTF-8 (curl, httpx, navegadores) llega como mojibake y recupera
    sus bytes originales al codificarla de nuevo en latin-1. Se compara con la clave
    esperada en UTF-8 y, si cabe en latin-1, tambien en latin-1 (clientes que la envien
    asi), evaluando todas las comparaciones sin cortocircuito. compare_digest con str no
    ASCII lanzaria TypeError (500).
    """
    raw = received.encode("latin-1", errors="replace")
    candidates = [expected.encode("utf-8")]
    try:
        candidates.append(expected.encode("latin-1"))
    except UnicodeEncodeError:
        pass
    matches = [hmac.compare_digest(raw, candidate) for candidate in candidates]
    return any(matches)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.session_factory = build_session_factory(settings.database_url)
        Path(settings.storage_dir).mkdir(parents=True, exist_ok=True)
        yield

    app = FastAPI(
        title="DocuIntel Facturas",
        description="Extraccion automatica de datos de facturas (IDP) con validacion fiscal.",
        version=__version__,
        lifespan=lifespan,
    )

    def require_api_key(
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> None:
        expected = settings.api_key
        if not expected:
            if settings.environment.lower() in {"prod", "production"}:
                raise HTTPException(503, "DOCU_API_KEY no configurada en produccion")
            return
        if not x_api_key or not _key_matches(x_api_key, expected):
            raise HTTPException(401, "API key invalida o ausente")

    @app.get("/health", tags=["sistema"])
    def health(request: Request):
        with request.app.state.session_factory() as session:
            session.execute(select(func.count(Document.id)))
        return {"status": "ok", "version": __version__, "environment": settings.environment}

    @app.get("/stats", tags=["sistema"], dependencies=[Depends(require_api_key)])
    def stats(request: Request):
        with request.app.state.session_factory() as session:
            rows = session.execute(
                select(Document.status, func.count(Document.id)).group_by(Document.status)
            ).all()
        return {"by_status": {status: count for status, count in rows}}

    def _store_and_enqueue(session_factory, doc_id: str, filename: str, ext: str, content: bytes):
        stored_path = Path(settings.storage_dir) / f"{doc_id}{ext}"
        stored_path.write_bytes(content)
        try:
            with session_factory() as session:
                session.add(Document(id=doc_id, filename=filename, status="pending"))
                session.commit()
        except Exception:
            # Sin fila en BD nadie va a procesar ni borrar el fichero.
            discard_upload(str(stored_path))
            raise
        try:
            return enqueue(doc_id, str(stored_path), settings, session_factory)
        except Exception as exc:
            # Sin broker (Redis caido) el documento se quedaba en "pending" para
            # siempre y el cliente recibia un 500 sin saber que hacer.
            logger.exception("No se pudo encolar %s", doc_id)
            with session_factory() as session:
                doc = session.get(Document, doc_id)
                if doc is not None:
                    doc.status = "error"
                    doc.error = "No se pudo encolar el procesado"
                    session.commit()
            discard_upload(str(stored_path))
            raise HTTPException(
                503, "Cola de procesado no disponible; reintenta mas tarde"
            ) from exc

    @app.post(
        "/documents",
        status_code=202,
        tags=["documentos"],
        dependencies=[Depends(require_api_key)],
    )
    async def upload_document(request: Request, file: UploadFile):
        max_bytes = settings.max_upload_mb * 1024 * 1024
        content = await file.read(max_bytes + 1)  # nunca carga en memoria mas del limite
        if len(content) > max_bytes:
            raise HTTPException(413, f"Fichero > {settings.max_upload_mb} MB")
        # Solo el nombre base, y como mucho 255 caracteres (limite de la columna): conserva
        # la extension y evita un error de BD con el fichero ya escrito en disco.
        filename = Path(file.filename or "").name[-255:] or "documento"
        ext = Path(filename).suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise HTTPException(415, f"Formato no soportado: {ext}")
        if not content:
            raise HTTPException(422, "Fichero vacio")

        doc_id = str(uuid.uuid4())
        # Escritura en disco, BD y encolado (o procesado OCR en modo sincrono) son
        # bloqueantes: fuera del event loop.
        mode = await run_in_threadpool(
            _store_and_enqueue, request.app.state.session_factory, doc_id, filename, ext, content
        )
        return {"document_id": doc_id, "status": "accepted", "processing_mode": mode}

    @app.get("/documents", tags=["documentos"], dependencies=[Depends(require_api_key)])
    def list_documents(
        request: Request,
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ):
        with request.app.state.session_factory() as session:
            query = select(Document).order_by(Document.created_at.desc()).limit(limit)
            if status:
                query = query.where(Document.status == status)
            docs = session.scalars(query).all()
        return {"documents": [d.to_dict(include_fields=False) for d in docs]}

    @app.get(
        "/documents/{document_id}",
        tags=["documentos"],
        dependencies=[Depends(require_api_key)],
    )
    def get_document(request: Request, document_id: str):
        with request.app.state.session_factory() as session:
            doc = session.get(Document, document_id)
        if doc is None:
            raise HTTPException(404, "Documento no encontrado")
        return doc.to_dict()

    return app


app = create_app()
