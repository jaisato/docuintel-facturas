import io
from pathlib import Path

import pytest

SAMPLE = (Path(__file__).parent.parent / "data" / "samples" / "factura_ejemplo.txt").read_bytes()


def test_health(client):
    assert client.get("/health").status_code == 200


def test_flujo_completo_subida_y_consulta(client):
    resp = client.post("/documents", files={"file": ("factura_ejemplo.txt", io.BytesIO(SAMPLE))})
    assert resp.status_code == 202
    doc_id = resp.json()["document_id"]
    assert resp.json()["processing_mode"] == "sync"

    resp = client.get(f"/documents/{doc_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "done"
    assert body["fields"]["invoice_number"] == "2026-0147"
    assert body["fields"]["total_amount"] == 6050.0
    assert body["validation"]["amounts_consistent"] is True
    assert body["confidence"] >= 0.8


def test_formato_no_soportado(client):
    resp = client.post("/documents", files={"file": ("datos.xlsx", io.BytesIO(b"x"))})
    assert resp.status_code == 415


def test_un_escaneo_tif_se_acepta(client):
    """La subida de un «factura.tif» se rechazaba con 415 antes de llegar al OCR."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", (8, 8), color=255).save(buf, format="TIFF")
    resp = client.post("/documents", files={"file": ("factura.tif", io.BytesIO(buf.getvalue()))})
    assert resp.status_code == 202, resp.text
    doc = client.get(f"/documents/{resp.json()['document_id']}").json()
    assert doc["filename"] == "factura.tif"


def test_fichero_vacio(client):
    resp = client.post("/documents", files={"file": ("vacia.txt", io.BytesIO(b""))})
    assert resp.status_code == 422


def test_documento_inexistente(client):
    assert client.get("/documents/00000000-0000-0000-0000-000000000000").status_code == 404


def test_listado_y_stats(client):
    client.post("/documents", files={"file": ("f1.txt", io.BytesIO(SAMPLE))})
    client.post("/documents", files={"file": ("f2.txt", io.BytesIO(SAMPLE))})

    resp = client.get("/documents")
    assert resp.status_code == 200
    docs = resp.json()["documents"]
    assert len(docs) >= 2
    assert "fields" not in docs[0]  # el listado es resumido

    resp = client.get("/documents", params={"status": "done"})
    assert all(d["status"] == "done" for d in resp.json()["documents"])

    stats = client.get("/stats").json()
    assert stats["by_status"].get("done", 0) >= 2


def test_fichero_mayor_que_el_limite_413(tmp_path):
    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings

    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path}/test.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
        max_upload_mb=1,
    )
    with TestClient(create_app(settings)) as c:
        payload = io.BytesIO(b"a" * (1024 * 1024 + 1))
        resp = c.post("/documents", files={"file": ("grande.txt", payload)})
    assert resp.status_code == 413
    assert not any((tmp_path / "uploads").iterdir())


def test_nombre_de_fichero_largo_se_trunca_conservando_la_extension(client):
    nombre = "a" * 400 + ".txt"
    resp = client.post("/documents", files={"file": (nombre, io.BytesIO(SAMPLE))})
    assert resp.status_code == 202
    doc = client.get(f"/documents/{resp.json()['document_id']}").json()
    assert len(doc["filename"]) == 255
    assert doc["filename"].endswith(".txt")
    assert doc["status"] == "done"


def test_sqlite_crea_el_directorio_de_la_base_de_datos(tmp_path):
    from docuintel.db import build_session_factory

    db_path = tmp_path / "no" / "existe" / "docuintel.db"
    with build_session_factory(f"sqlite:///{db_path}")() as session:
        assert session.bind is not None
    assert db_path.exists()


def test_sqlite_en_memoria_funciona_desde_el_threadpool(tmp_path):
    """La subida guarda en BD desde el threadpool: con :memory: debe ver las tablas."""
    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings

    settings = Settings(
        environment="test",
        database_url="sqlite:///:memory:",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
    )
    with TestClient(create_app(settings)) as c:
        resp = c.post("/documents", files={"file": ("factura.txt", io.BytesIO(SAMPLE))})
        assert resp.status_code == 202
        doc = c.get(f"/documents/{resp.json()['document_id']}").json()
    assert doc["status"] == "done"


def test_fallo_al_encolar_responde_503_y_no_deja_el_documento_pendiente(client, monkeypatch):
    from docuintel.api import main

    def broker_caido(*args, **kwargs):
        raise ConnectionError("redis://redis:6379/0 no responde")

    monkeypatch.setattr(main, "enqueue", broker_caido)
    resp = client.post("/documents", files={"file": ("factura.txt", io.BytesIO(SAMPLE))})
    assert resp.status_code == 503
    docs = client.get("/documents").json()["documents"]
    assert [d["status"] for d in docs] == ["error"]
    assert "redis" not in docs[0]["error"]


def test_el_worker_tiene_limite_blando_antes_del_duro():
    tasks = pytest.importorskip("docuintel.tasks")
    conf = tasks.celery_app.conf
    assert conf.task_soft_time_limit < conf.task_time_limit


def test_factura_incoherente_queda_en_needs_review(client):
    manipulada = SAMPLE.decode("utf-8").replace("6.050,00", "9.999,00").encode("utf-8")
    resp = client.post("/documents", files={"file": ("erronea.txt", io.BytesIO(manipulada))})
    assert resp.status_code == 202
    doc_id = resp.json()["document_id"]
    doc = client.get(f"/documents/{doc_id}").json()
    assert doc["status"] == "needs_review"


def test_factura_con_un_iban_que_no_valida_queda_en_needs_review(client):
    """Con todo lo demas correcto quedaba en "done", con la confianza en 0,9. El motivo
    de la revision se guarda con las validaciones y sale en la consulta."""
    con_errata = SAMPLE.decode("utf-8").replace("0005 1332", "0005 1333").encode("utf-8")
    resp = client.post("/documents", files={"file": ("errata.txt", io.BytesIO(con_errata))})
    assert resp.status_code == 202
    doc = client.get(f"/documents/{resp.json()['document_id']}").json()
    assert doc["status"] == "needs_review"
    assert doc["confidence"] == 0.9
    assert doc["fields"]["iban"] == "ES9121000418450200051333"
    assert "iban_is_whole" not in doc["fields"]
    assert doc["validation"]["iban_errors"] == [
        "El IBAN ES9121000418450200051333 no supera su control (modulo 97): "
        "puede llevar una errata"
    ]


def test_autenticacion_por_api_key_cuando_esta_configurada(tmp_path):
    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings

    settings = Settings(
        environment="prod",
        api_key="secreto-docu",
        database_url=f"sqlite:///{tmp_path}/auth.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
    )
    with TestClient(create_app(settings)) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/documents").status_code == 401
        assert c.get("/stats").status_code == 401
        assert c.get("/documents", headers={"X-API-Key": "secreto-docu"}).status_code == 200
        assert c.get("/stats", headers={"X-API-Key": "secreto-docu"}).status_code == 200
        # Una clave con caracteres no ASCII es un 401, no un error del servidor
        mala = {"X-API-Key": "contraseña".encode("latin-1")}
        assert c.get("/documents", headers=mala).status_code == 401


def test_api_key_con_caracteres_no_ascii_autentica(tmp_path):
    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings

    clave = "clave-ñ-2026"
    settings = Settings(
        environment="prod",
        api_key=clave,
        database_url=f"sqlite:///{tmp_path}/auth-utf8.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
    )
    with TestClient(create_app(settings)) as c:
        # curl, httpx y los navegadores envian la cabecera en UTF-8 y Starlette la
        # decodifica como latin-1: la clave tiene que seguir autenticando
        assert c.get("/stats", headers={"X-API-Key": clave.encode("utf-8")}).status_code == 200
        # y tambien si el cliente la envia en latin-1
        assert c.get("/stats", headers={"X-API-Key": clave.encode("latin-1")}).status_code == 200
        assert c.get("/stats", headers={"X-API-Key": "clave-n-2026"}).status_code == 401


def _uploads(tmp_path):
    return sorted(p.name for p in (tmp_path / "uploads").iterdir())


def test_el_fichero_subido_se_borra_tras_procesarlo(client, tmp_path):
    ok = client.post("/documents", files={"file": ("factura.txt", io.BytesIO(SAMPLE))})
    assert ok.status_code == 202
    roto = client.post("/documents", files={"file": ("roto.pdf", io.BytesIO(b"%PDF-1.4 basura"))})
    assert roto.status_code == 202
    assert _uploads(tmp_path) == []
    doc = client.get(f"/documents/{roto.json()['document_id']}").json()
    assert doc["status"] == "error"
    assert "/" not in doc["error"] and str(tmp_path) not in doc["error"]


def test_se_pueden_conservar_los_ficheros_subidos(tmp_path):
    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings

    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path}/test.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
        delete_uploads_after_processing=False,
    )
    with TestClient(create_app(settings)) as c:
        resp = c.post("/documents", files={"file": ("factura.txt", io.BytesIO(SAMPLE))})
    assert _uploads(tmp_path) == [f"{resp.json()['document_id']}.txt"]


def test_fallo_al_encolar_borra_el_fichero(client, monkeypatch, tmp_path):
    from docuintel.api import main

    def broker_caido(*args, **kwargs):
        raise ConnectionError("sin broker")

    monkeypatch.setattr(main, "enqueue", broker_caido)
    resp = client.post("/documents", files={"file": ("f.txt", io.BytesIO(SAMPLE))})
    assert resp.status_code == 503
    assert _uploads(tmp_path) == []


def test_una_entrega_repetida_no_sobrescribe_un_documento_ya_procesado(tmp_path):
    import logging

    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings
    from docuintel.processing import run_processing

    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path}/test.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
    )
    app = create_app(settings)
    # configure_logging() sustituye los handlers del root (y con ellos el de caplog):
    # se escucha directamente al logger del modulo.
    registros: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = registros.append
    logging.getLogger("docuintel.processing").addHandler(handler)
    try:
        with TestClient(app) as c:
            resp = c.post("/documents", files={"file": ("factura.txt", io.BytesIO(SAMPLE))})
            doc_id = resp.json()["document_id"]
            antes = c.get(f"/documents/{doc_id}").json()
            assert antes["status"] == "done" and _uploads(tmp_path) == []
            # Celery con acks_late reentrega la tarea si el worker pierde el broker
            # entre el commit y el ack: el fichero ya se borro y no hay nada que rehacer.
            ruta = str(tmp_path / "uploads" / f"{doc_id}.txt")
            run_processing(doc_id, ruta, settings, app.state.session_factory)
            despues = c.get(f"/documents/{doc_id}").json()
    finally:
        logging.getLogger("docuintel.processing").removeHandler(handler)
    assert despues["status"] == "done"
    assert despues["fields"] == antes["fields"] and despues["error"] is None
    assert any("entrega repetida ignorada" in r.getMessage() for r in registros)


def _volcado_a_temporales(monkeypatch) -> list[int]:
    """Bytes que el parser multipart de Starlette escribe en sus temporales."""
    import tempfile

    from starlette import formparsers

    escritos: list[int] = []

    class Registrado(tempfile.SpooledTemporaryFile):
        def write(self, s):
            escritos.append(len(s))
            return super().write(s)

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", Registrado)
    return escritos


def _cliente_con_limite(tmp_path, max_upload_mb=1):
    from fastapi.testclient import TestClient

    from docuintel.api.main import create_app
    from docuintel.config import Settings

    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path}/limite.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
        max_upload_mb=max_upload_mb,
    )
    return TestClient(create_app(settings))


def test_un_cuerpo_declarado_mayor_que_el_limite_es_413_sin_llegar_al_endpoint(
    tmp_path, monkeypatch
):
    from docuintel.api import main

    def no_deberia_llamarse(*args, **kwargs):
        raise AssertionError("el endpoint no debe procesar un cuerpo demasiado grande")

    monkeypatch.setattr(main, "enqueue", no_deberia_llamarse)
    escritos = _volcado_a_temporales(monkeypatch)
    with _cliente_con_limite(tmp_path) as c:
        payload = io.BytesIO(b"a" * (2 * 1024 * 1024))
        resp = c.post("/documents", files={"file": ("grande.txt", payload)})
        assert resp.status_code == 413
        assert c.get("/documents").json()["documents"] == []
    # Ni un byte del fichero llego a volcarse a disco
    assert sum(escritos) == 0
    assert not any((tmp_path / "uploads").iterdir())


def test_un_cuerpo_sin_content_length_se_corta_al_pasar_el_limite(tmp_path, monkeypatch):
    """Con Transfer-Encoding: chunked no hay Content-Length que mirar: se cuentan bytes."""
    frontera = "limite"
    cabecera = (
        f'--{frontera}\r\nContent-Disposition: form-data; name="file"; '
        'filename="grande.txt"\r\nContent-Type: text/plain\r\n\r\n'
    ).encode()

    def trozos():
        yield cabecera
        for _ in range(4):
            yield b"a" * (512 * 1024)
        yield f"\r\n--{frontera}--\r\n".encode()

    escritos = _volcado_a_temporales(monkeypatch)
    with _cliente_con_limite(tmp_path) as c:
        resp = c.post(
            "/documents",
            content=trozos(),
            headers={"Content-Type": f"multipart/form-data; boundary={frontera}"},
        )
        assert resp.status_code == 413
        assert c.get("/documents").json()["documents"] == []
    assert sum(escritos) <= 1024 * 1024 + 64 * 1024
    assert not any((tmp_path / "uploads").iterdir())


def test_un_fichero_dentro_del_limite_sigue_pasando(tmp_path):
    with _cliente_con_limite(tmp_path) as c:
        resp = c.post("/documents", files={"file": ("factura.txt", io.BytesIO(SAMPLE))})
    assert resp.status_code == 202


def _documento_en_curso(tmp_path):
    from docuintel.db import Document, build_session_factory

    session_factory = build_session_factory(f"sqlite:///{tmp_path}/interrumpido.db")
    fichero = tmp_path / "uploads" / "doc.pdf"
    fichero.parent.mkdir(parents=True, exist_ok=True)
    fichero.write_bytes(b"%PDF-1.4")
    with session_factory() as session:
        session.add(Document(id="doc-1", filename="f.pdf", status="processing"))
        session.add(Document(id="doc-2", filename="g.pdf", status="done"))
        session.commit()
    return session_factory, fichero


def test_un_procesado_interrumpido_deja_el_documento_en_error(tmp_path):
    from billiard.exceptions import WorkerLostError

    from docuintel.config import Settings
    from docuintel.db import Document
    from docuintel.processing import mark_interrupted

    session_factory, fichero = _documento_en_curso(tmp_path)
    settings = Settings(environment="test")
    exc = WorkerLostError("Worker exited prematurely: signal 9 (SIGKILL)")
    assert mark_interrupted("doc-1", str(fichero), settings, session_factory, exc)
    # Un documento ya terminado no se toca (p. ej. si el fallo llega tarde)
    assert not mark_interrupted("doc-2", str(fichero), settings, session_factory, exc)
    with session_factory() as session:
        doc = session.get(Document, "doc-1")
        assert doc.status == "error"
        assert doc.error == "El procesado se interrumpio de forma inesperada"
        assert session.get(Document, "doc-2").status == "done"
    assert not fichero.exists()


def test_la_senal_de_fallo_de_celery_marca_el_documento(tmp_path, monkeypatch):
    tasks = pytest.importorskip("docuintel.tasks")
    from celery.exceptions import TimeLimitExceeded
    from celery.signals import task_failure

    from docuintel.config import Settings
    from docuintel.db import Document

    session_factory, fichero = _documento_en_curso(tmp_path)
    settings = Settings(environment="test", database_url=f"sqlite:///{tmp_path}/interrumpido.db")
    monkeypatch.setattr(tasks, "settings", settings)
    # Otra tarea que falle no es asunto de este manejador
    otra = type("OtraTarea", (), {"name": "otra.tarea"})()
    task_failure.send(sender=otra, task_id="t0", exception=TimeLimitExceeded(300),
                      args=("doc-1", str(fichero)), kwargs={})
    with session_factory() as session:
        assert session.get(Document, "doc-1").status == "processing"

    task_failure.send(sender=tasks.process_document_task, task_id="t1",
                      exception=TimeLimitExceeded(300), args=("doc-1", str(fichero)), kwargs={})
    with session_factory() as session:
        doc = session.get(Document, "doc-1")
        assert doc.status == "error"
        assert doc.error == "Tiempo de procesado agotado"
    assert not fichero.exists()


def _bd_caida():
    from sqlalchemy.exc import OperationalError

    return OperationalError("SELECT 1", {}, ConnectionError("server closed the connection"))


def test_un_fallo_de_la_bd_en_el_worker_se_reintenta(tmp_path, monkeypatch):
    """max_retries estaba declarado pero nada reintentaba: con Postgres reiniciandose
    la tarea fallaba a la primera y el documento se quedaba en "pending"."""
    tasks = pytest.importorskip("docuintel.tasks")
    from docuintel.config import Settings

    bd = f"sqlite:///{tmp_path}/reintento.db"
    monkeypatch.setattr(tasks, "settings", Settings(environment="test", database_url=bd))
    monkeypatch.setattr(tasks, "_get_session_factory", lambda: None)
    llamadas = []

    def run_processing(document_id, file_path, settings, session_factory):
        llamadas.append(document_id)
        if len(llamadas) == 1:
            raise _bd_caida()

    monkeypatch.setattr(tasks, "run_processing", run_processing)
    resultado = tasks.process_document_task.apply(args=("doc-1", str(tmp_path / "f.pdf")))
    assert resultado.successful()
    assert llamadas == ["doc-1", "doc-1"]


def test_agotados_los_reintentos_la_tarea_falla(tmp_path, monkeypatch):
    tasks = pytest.importorskip("docuintel.tasks")
    from sqlalchemy.exc import OperationalError

    from docuintel.config import Settings

    bd = f"sqlite:///{tmp_path}/agotados.db"
    monkeypatch.setattr(tasks, "settings", Settings(environment="test", database_url=bd))
    monkeypatch.setattr(tasks, "_get_session_factory", lambda: None)
    llamadas = []

    def run_processing(document_id, file_path, settings, session_factory):
        llamadas.append(document_id)
        raise _bd_caida()

    monkeypatch.setattr(tasks, "run_processing", run_processing)
    resultado = tasks.process_document_task.apply(args=("doc-1", str(tmp_path / "f.pdf")))
    assert resultado.failed()
    assert isinstance(resultado.result, OperationalError)
    assert len(llamadas) == 1 + tasks.process_document_task.max_retries


def test_los_reintentos_esperan_5_y_10_segundos(tmp_path, monkeypatch):
    """Por defecto Celery sortea la espera de cada reintento entre cero y su tope
    (retry_jitter): los dos reintentos podian salir seguidos, sin dar tiempo a que
    Postgres volviera, y el documento se quedaba en "pending" igual que sin reintentos."""
    tasks = pytest.importorskip("docuintel.tasks")
    from docuintel.config import Settings

    bd = f"sqlite:///{tmp_path}/esperas.db"
    monkeypatch.setattr(tasks, "settings", Settings(environment="test", database_url=bd))
    monkeypatch.setattr(tasks, "_get_session_factory", lambda: None)

    def run_processing(document_id, file_path, settings, session_factory):
        raise _bd_caida()

    monkeypatch.setattr(tasks, "run_processing", run_processing)
    esperas = []
    retry = tasks.process_document_task.retry

    def retry_anotando(*args, **kwargs):
        esperas.append(kwargs.get("countdown"))
        return retry(*args, **kwargs)

    monkeypatch.setattr(tasks.process_document_task, "retry", retry_anotando)
    # El sorteo, en su valor mas bajo. Sin retry_jitter no se consulta.
    monkeypatch.setattr("celery.utils.time.random.randrange", lambda tope: 0)
    resultado = tasks.process_document_task.apply(args=("doc-1", str(tmp_path / "f.pdf")))
    assert resultado.failed()
    # La tercera llamada a retry es la que se rinde: su espera no llega a usarse.
    assert esperas[:2] == [5, 10]
    assert len(esperas) == 1 + tasks.process_document_task.max_retries
