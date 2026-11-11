"""Parser de facturas espanolas: regex + normalizacion de formatos locales.

Extrae: numero de factura, fecha de emision, NIF/CIF de emisor y cliente,
base imponible, tipo y cuota de IVA, total e IBAN. Los importes aceptan
formato espanol (1.234,56) e internacional (1,234.56 / 1234.56).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from docuintel.validators import IBAN_LENGTHS

MONTHS_ES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}

TAX_ID_PATTERN = r"(?:[A-HJNP-SUW]\d{7}[0-9A-J]|\d{8}[A-Z]|[XYZ]\d{7}[A-Z])"


@dataclass
class InvoiceFields:
    invoice_number: str | None = None
    issue_date: str | None = None  # ISO YYYY-MM-DD
    emitter_tax_id: str | None = None
    customer_tax_id: str | None = None
    base_amount: float | None = None
    tax_rate: float | None = None
    tax_amount: float | None = None
    total_amount: float | None = None
    iban: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def parse_amount(raw: str) -> float | None:
    """Convierte '1.234,56', '1,234.56' o '1234.56' a float."""
    value = raw.strip().replace("€", "").replace("EUR", "").strip()
    value = re.sub(r"[^\d.,-]", "", value)
    if not value:
        return None
    if "," in value and "." in value:
        if value.rfind(",") > value.rfind("."):  # formato espanol 1.234,56
            value = value.replace(".", "").replace(",", ".")
        else:  # formato anglosajon 1,234.56
            value = value.replace(",", "")
    elif "," in value:
        value = value.replace(",", ".")
    try:
        return round(float(value), 2)
    except ValueError:
        return None


def parse_date(text: str) -> str | None:
    """Devuelve la primera fecha encontrada en formato ISO."""
    match = re.search(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b", text)
    if match:
        day, month, year = int(match[1]), int(match[2]), int(match[3])
        if 1 <= day <= 31 and 1 <= month <= 12:
            return f"{year:04d}-{month:02d}-{day:02d}"
    match = re.search(
        r"\b(\d{1,2})\s+de\s+([a-zA-Z]+)\s+de\s+(\d{4})\b", text, flags=re.IGNORECASE
    )
    if match:
        month_number = MONTHS_ES.get(match[2].lower())
        if month_number:
            return f"{int(match[3]):04d}-{month_number:02d}-{int(match[1]):02d}"
    return None


# Como mucho 30 caracteres: ningun importe real los pasa, y con `+` la comprobacion
# NOT_PERCENT recorria de nuevo toda la tira de digitos en cada retroceso (coste
# cuadratico con un texto como "IVA: 111...1%").
AMOUNT = r"([\d.,]{1,30})\s*(?:€|EUR)?"
# Un numero seguido de "%" es un tipo, no un importe ("Tipo de IVA: 21%"). La
# comprobacion absorbe los digitos restantes para que el regex no retroceda a "2".
NOT_PERCENT = r"(?![\d.,]*\s*%)"
_WHITESPACE_RUN = re.compile(r"\s+")


def _trim_iban(iban: str) -> str:
    """El IBAN sin lo que su patron se lleva de mas, si su pais tiene longitud fija.

    El patron admite de cuatro a siete grupos de cuatro caracteres con un espacio o
    un salto de linea entre ellos, asi que tambien casa con lo que sigue al IBAN si
    son cuatro u ocho letras o digitos: "...0005 1332" y, en la linea siguiente,
    "Tipo de IVA" daban un IBAN acabado en TIPO, que no valida. Un IBAN espanol
    tiene 24 caracteres: lo que pase de ahi no es suyo. De un pais cuya longitud no
    se conoce no se quita nada.
    """
    length = IBAN_LENGTHS.get(iban[:2])
    return iban[:length] if length and len(iban) > length else iban


class InvoiceParser:
    def parse(self, text: str) -> InvoiceFields:
        # Los patrones encadenan `\s*`, `[:\s]` y `\s*`: ante una tira larga de
        # espacios que no acaba en un valor, el motor de regex prueba todas las
        # formas de repartirla (coste cubico; 2.000 espacios tras "factura" eran un
        # minuto de CPU sin posibilidad de interrumpirlo, y el fichero lo controla
        # quien lo sube). Con cada tira reducida a un espacio los patrones casan
        # igual y el coste es lineal.
        original = text
        text = _WHITESPACE_RUN.sub(" ", text)
        fields = InvoiceFields()
        fields.invoice_number = self._search(
            text,
            # Con al menos un digito: "Factura simplificada/rectificativa" no es un numero
            r"(?:factura(?:\s+(?:simplificada|rectificativa|proforma))?|invoice)"
            r"\s*(?:n[ºo°.:]*|num\.?:?|numero:?|#)?\s*[:\s]\s*"
            r"((?=[A-Z0-9\-/_]*\d)[A-Z0-9][A-Z0-9\-/_]{1,24})",
        )
        fields.issue_date = parse_date(text)

        tax_ids = re.findall(rf"\b{TAX_ID_PATTERN}\b", text.upper())
        unique_ids = list(dict.fromkeys(tax_ids))
        if unique_ids:
            fields.emitter_tax_id = unique_ids[0]
        if len(unique_ids) > 1:
            fields.customer_tax_id = unique_ids[1]

        base_raw = self._search(text, rf"base\s+imponible\s*[:\s]\s*{AMOUNT}")
        if not base_raw:
            base_raw = self._search(text, rf"\bsub[\s-]?total\s*[:\s]\s*{AMOUNT}")
        fields.base_amount = parse_amount(base_raw) if base_raw else None

        rate_raw = self._search(text, r"IVA\s*[:(]?\s*(\d{1,2}(?:[.,]\d{1,2})?)\s*%")
        fields.tax_rate = parse_amount(rate_raw) if rate_raw else None

        tax_raw = self._search(
            text,
            rf"(?:cuota\s+)?IVA(?:\s*\(?\s*\d{{1,2}}(?:[.,]\d{{1,2}})?\s*%\s*\)?)?\s*[:\s]\s*"
            rf"{AMOUNT}{NOT_PERCENT}",
        )
        fields.tax_amount = parse_amount(tax_raw) if tax_raw else None

        total_raw = self._search(
            text,
            rf"(?<!sub)(?<!sub-)(?<!sub\s)\btotal"
            rf"(?:\s+factura|\s+a\s+pagar|\s*\(?\s*IVA\s+incluido\s*\)?)?\s*[:\s]\s*{AMOUNT}",
        )
        fields.total_amount = parse_amount(total_raw) if total_raw else None

        # El IBAN, en el texto original: su patron admite un solo espacio entre
        # grupos (`\s?`), y con las tiras reducidas a uno un salto CRLF o una linea
        # en blanco ya no lo separaban de la linea siguiente ("...1332" + "Tipo de
        # IVA" daba un IBAN acabado en TIPO). Sus repeticiones estan acotadas, asi
        # que su coste ya es lineal sin normalizar.
        iban_match = re.search(
            r"\b([A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){4,7}|[A-Z]{2}\d{22})\b", original.upper()
        )
        if iban_match:
            fields.iban = _trim_iban(re.sub(r"\s", "", iban_match[1]))
        return fields

    @staticmethod
    def _search(text: str, pattern: str) -> str | None:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        return match[1].strip() if match else None
