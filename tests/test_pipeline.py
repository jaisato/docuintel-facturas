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


def _pdf_en_blanco(*tamanos):
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    for ancho, alto in tamanos:
        writer.add_blank_page(width=ancho, height=alto)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _ocr_simulado(monkeypatch):
    """pdf2image y pytesseract de mentira: registran cada llamada."""
    import sys
    import types

    from docuintel import ocr

    rasterizadas: list[dict] = []
    reconocidas: list[dict] = []

    def convert_from_bytes(content, **kwargs):
        rasterizadas.append(kwargs)
        return [f"pagina-{kwargs['first_page']}"]

    def image_to_string(imagen, **kwargs):
        reconocidas.append(kwargs)
        return f"texto de {imagen}"

    monkeypatch.setitem(
        sys.modules, "pdf2image", types.SimpleNamespace(convert_from_bytes=convert_from_bytes)
    )
    monkeypatch.setitem(
        sys.modules, "pytesseract", types.SimpleNamespace(image_to_string=image_to_string)
    )
    monkeypatch.setattr(ocr, "_pdf_text", lambda content, *a: "")  # PDF escaneado, sin texto
    return rasterizadas, reconocidas


def test_ocr_de_pdf_limita_las_paginas_rasterizadas(monkeypatch):
    from docuintel import ocr

    rasterizadas, reconocidas = _ocr_simulado(monkeypatch)
    a4 = (595, 842)
    texto = ocr.extract_text("escaneada.pdf", _pdf_en_blanco(*[a4] * 5), max_ocr_pages=3)
    assert texto == "texto de pagina-1\n\ntexto de pagina-2\n\ntexto de pagina-3"
    # Una pagina por llamada (solo una en memoria), en grises y con timeout
    assert [(r["first_page"], r["last_page"]) for r in rasterizadas] == [(1, 1), (2, 2), (3, 3)]
    assert all(r["dpi"] == 300 and r["grayscale"] for r in rasterizadas)
    assert all(r["timeout"] > 0 for r in rasterizadas)
    assert all(r["timeout"] > 0 and r["lang"] == "spa" for r in reconocidas)


def test_una_pagina_enorme_se_rasteriza_a_menos_dpi(monkeypatch):
    from docuintel import ocr

    rasterizadas, _ = _ocr_simulado(monkeypatch)
    # 200 x 200 pulgadas (el maximo del formato PDF): 3.600 Mpx a 300 dpi
    ocr.extract_text("plano.pdf", _pdf_en_blanco((595, 842), (14400, 14400)), max_ocr_pages=5)
    assert rasterizadas[0]["dpi"] == 300
    dpi = rasterizadas[1]["dpi"]
    assert dpi < 300
    assert (200 * dpi) ** 2 <= ocr.MAX_OCR_PAGE_PIXELS
    assert ocr.ocr_dpi(595, 842) == 300


def _imagen(formato, tamano=(8, 8)):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", tamano, color=255).save(buf, format=formato)
    return buf.getvalue()


def test_ocr_de_imagen_solo_acepta_los_formatos_soportados(monkeypatch):
    from PIL import UnidentifiedImageError

    from docuintel import ocr

    _, reconocidas = _ocr_simulado(monkeypatch)
    assert ocr.extract_text("escaneo.png", _imagen("PNG")).startswith("texto de")
    # Un BMP (o un PSD, un EPS...) renombrado a .png no llega a decodificarse
    with pytest.raises(UnidentifiedImageError):
        ocr.extract_text("escaneo.png", _imagen("BMP"))
    assert len(reconocidas) == 1


def test_ocr_de_imagen_rechaza_las_que_pillow_solo_avisa(monkeypatch):
    from PIL import Image

    from docuintel import ocr
    from docuintel.processing import public_error

    _ocr_simulado(monkeypatch)
    # Entre MAX_IMAGE_PIXELS y el doble, Pillow solo emite un aviso
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.warns(Image.DecompressionBombWarning), pytest.raises(
        Image.DecompressionBombError
    ) as info:
        ocr.extract_text("grande.jpg", _imagen("JPEG", (12, 12)))
    assert public_error(info.value) == "Imagen demasiado grande"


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
