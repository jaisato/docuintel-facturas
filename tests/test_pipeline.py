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
