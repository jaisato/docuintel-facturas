import pytest

from docuintel.ocr import UnsupportedFormatError
from docuintel.pipeline import process_document


def test_factura_valida_alta_confianza(sample_invoice_text):
    result = process_document("factura.txt", sample_invoice_text.encode("utf-8"))
    assert result["fields"]["total_amount"] == 6050.0
    assert result["validation"]["emitter_tax_id_valid"] is True
    assert result["validation"]["iban_valid"] is True
    assert result["validation"]["amounts_consistent"] is True
    assert result["confidence"] >= 0.8
    assert result["needs_review"] is False


def test_importes_incoherentes_bajan_confianza(sample_invoice_text):
    manipulada = sample_invoice_text.replace("TOTAL FACTURA: 6.050,00", "TOTAL FACTURA: 9.999,00")
    result = process_document("factura.txt", manipulada.encode("utf-8"))
    assert result["validation"]["amounts_consistent"] is False
    assert result["needs_review"] is True


def test_documento_pobre_necesita_revision():
    result = process_document("nota.txt", b"Nota interna sin datos fiscales relevantes")
    assert result["confidence"] < 0.5
    assert result["needs_review"] is True


def test_formato_no_soportado():
    with pytest.raises(UnsupportedFormatError):
        process_document("datos.xlsx", b"contenido")


def test_ocr_de_pdf_limita_las_paginas_rasterizadas(monkeypatch):
    import sys
    import types

    from docuintel import ocr

    llamadas = {}

    def convert_from_bytes(content, **kwargs):
        llamadas.update(kwargs)
        return ["pagina"]

    monkeypatch.setitem(
        sys.modules, "pdf2image", types.SimpleNamespace(convert_from_bytes=convert_from_bytes)
    )
    monkeypatch.setitem(
        sys.modules, "pytesseract", types.SimpleNamespace(image_to_string=lambda p, lang: "texto")
    )
    monkeypatch.setattr(ocr, "_pdf_text", lambda content, *a: "")  # PDF escaneado, sin texto
    texto = ocr.extract_text("escaneada.pdf", b"%PDF", max_ocr_pages=3)
    assert texto == "texto"
    assert llamadas["first_page"] == 1
    assert llamadas["last_page"] == 3


def test_extraccion_de_texto_de_pdf_limita_las_paginas(monkeypatch):
    import io

    from pypdf import PageObject, PdfWriter

    from docuintel import ocr

    writer = PdfWriter()
    for _ in range(30):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)

    leidas = []
    monkeypatch.setattr(PageObject, "extract_text", lambda self, *a, **k: leidas.append(1) or "")
    ocr._pdf_text(buf.getvalue(), 5)
    assert len(leidas) == 5


def test_errores_internos_no_llegan_al_cliente():
    from docuintel.ocr import UnsupportedFormatError
    from docuintel.processing import public_error

    assert public_error(OSError("[Errno 2] /data/uploads/abc.pdf")) == (
        "Error interno procesando el documento"
    )
    assert public_error(UnsupportedFormatError("Formato no soportado: .doc")) == (
        "Formato no soportado: .doc"
    )

    class PdfReadError(Exception):  # mismo nombre que la de pypdf
        pass

    class Hija(PdfReadError):
        pass

    assert public_error(Hija("xref en /tmp/x")) == "PDF ilegible o danado"
