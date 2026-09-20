import io
from pathlib import Path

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
