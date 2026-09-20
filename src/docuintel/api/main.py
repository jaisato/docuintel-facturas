"""API HTTP: subida de documentos y consulta de resultados de extraccion."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, select

from docuintel import __version__
from docuintel.config import Settings, get_settings
from docuintel.db import Document, build_session_factory
from docuintel.logging_conf import configure_logging
from docuintel.ocr import SUPPORTED_EXTENSIONS
from docuintel.processing import enqueue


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

    @app.get("/health", tags=["sistema"])
    def health(request: Request):
        with request.app.state.session_factory() as session:
            session.execute(select(func.count(Document.id)))
        return {"status": "ok", "version": __version__, "environment": settings.environment}

    @app.get("/stats", tags=["sistema"])
    def stats(request: Request):
        with request.app.state.session_factory() as session:
            rows = session.execute(
                select(Document.status, func.count(Document.id)).group_by(Document.status)
            ).all()
        return {"by_status": {status: count for status, count in rows}}

    @app.post("/documents", status_code=202, tags=["documentos"])
    async def upload_document(request: Request, file: UploadFile):
        content = await file.read()
        if len(content) > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"Fichero > {settings.max_upload_mb} MB")
        filename = file.filename or "documento"
        ext = Path(filename).suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise HTTPException(415, f"Formato no soportado: {ext}")
        if not content:
            raise HTTPException(422, "Fichero vacio")

        doc_id = str(uuid.uuid4())
        stored_path = Path(settings.storage_dir) / f"{doc_id}{ext}"
        stored_path.write_bytes(content)

        session_factory = request.app.state.session_factory
        with session_factory() as session:
            session.add(Document(id=doc_id, filename=filename, status="pending"))
            session.commit()
        mode = enqueue(doc_id, str(stored_path), settings, session_factory)
        return {"document_id": doc_id, "status": "accepted", "processing_mode": mode}

    @app.get("/documents", tags=["documentos"])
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

    @app.get("/documents/{document_id}", tags=["documentos"])
    def get_document(request: Request, document_id: str):
        with request.app.state.session_factory() as session:
            doc = session.get(Document, document_id)
        if doc is None:
            raise HTTPException(404, "Documento no encontrado")
        return doc.to_dict()

    return app


app = create_app()
