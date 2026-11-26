"""Pipeline de procesado: texto -> campos -> validaciones -> confianza."""

from __future__ import annotations

from typing import Any

from docuintel.extraction import InvoiceParser
from docuintel.ocr import extract_text
from docuintel.validators import validate_amounts, validate_iban, validate_tax_id

CORE_FIELDS = ["invoice_number", "issue_date", "emitter_tax_id", "base_amount", "total_amount"]
# Los que identifican la factura: sin ellos no se puede registrar (libro de facturas
# recibidas, SII). Que falte la base o el total ya la manda a revision validate_amounts.
IDENTIFICATION_FIELDS = ["invoice_number", "issue_date", "emitter_tax_id"]


def process_document(
    filename: str,
    content: bytes,
    *,
    min_pdf_text_chars: int = 50,
    ocr_language: str = "spa",
    max_ocr_pages: int = 10,
    max_pdf_pages: int = 50,
) -> dict[str, Any]:
    """Procesa un documento y devuelve campos, validaciones y confianza [0-1]."""
    text = extract_text(
        filename,
        content,
        min_pdf_text_chars=min_pdf_text_chars,
        ocr_language=ocr_language,
        max_ocr_pages=max_ocr_pages,
        max_pdf_pages=max_pdf_pages,
    )
    fields = InvoiceParser().parse(text)

    checks: dict[str, Any] = {}
    if fields.emitter_tax_id:
        checks["emitter_tax_id_valid"] = validate_tax_id(fields.emitter_tax_id)
    if fields.customer_tax_id:
        checks["customer_tax_id_valid"] = validate_tax_id(fields.customer_tax_id)
    if fields.iban:
        checks["iban_valid"] = validate_iban(fields.iban)
    amounts_ok, amount_errors = validate_amounts(
        fields.base_amount, fields.tax_amount, fields.total_amount, fields.tax_rate
    )
    checks["amounts_consistent"] = amounts_ok
    if amount_errors:
        checks["amount_errors"] = amount_errors

    # El IBAN de la factura con una errata: de cuerpo entero y no valida. Lo que sale
    # en `iban` sin ser un IBAN (el CUPS de una factura de la luz sin IBAN, un numero
    # de pedido) tampoco valida, pero no es una errata y no cuenta aqui.
    iban_errata = fields.iban_is_whole and not checks.get("iban_valid", True)
    if iban_errata:
        checks["iban_errors"] = [
            f"El IBAN {fields.iban} no supera su control (modulo 97): puede llevar una errata"
        ]

    # Con un solo campo de los cinco ausente, o una sola validacion fallida, la confianza
    # no baja de 0,88 (0,867 con un NIF que no valida): por encima del umbral, la
    # factura pasaba sin revision sin numero, sin fecha o con un emisor que no existe.
    missing = [name for name in IDENTIFICATION_FIELDS if getattr(fields, name) is None]
    if missing:
        checks["missing_fields"] = missing
    emitter_invalid = checks.get("emitter_tax_id_valid") is False
    if emitter_invalid:
        checks["tax_id_errors"] = [
            f"El NIF del emisor {fields.emitter_tax_id} no supera su control: "
            "puede llevar una errata"
        ]

    confidence = _confidence(fields.to_dict(), checks)
    # Regla de negocio: una factura con importes incoherentes SIEMPRE pasa a
    # revision humana, aunque el resto de campos y validaciones sean correctos.
    # Lo mismo con el IBAN: con el resto correcto la confianza se quedaba en 0,9 y
    # la factura pasaba sin revision con una cuenta a la que no se puede pagar. Y con
    # la que no se puede registrar: sin numero, fecha o NIF del emisor, o con un NIF
    # del emisor que no valida. El del cliente es el de quien la recibe, que ya lo sabe.
    needs_review = (
        confidence < 0.8 or not amounts_ok or iban_errata or bool(missing) or emitter_invalid
    )
    return {
        "raw_text": text,
        "fields": fields.to_dict(),
        "validation": checks,
        "confidence": confidence,
        "needs_review": needs_review,
    }


def _confidence(fields: dict[str, Any], checks: dict[str, Any]) -> float:
    found = sum(1 for f in CORE_FIELDS if fields.get(f) is not None)
    completeness = found / len(CORE_FIELDS)
    bool_checks = [v for v in checks.values() if isinstance(v, bool)]
    correctness = sum(bool_checks) / len(bool_checks) if bool_checks else 0.5
    return round(0.6 * completeness + 0.4 * correctness, 3)
