"""Validadores de identificadores fiscales y bancarios espanoles.

Implementados desde cero (auditables y testeables):
  - NIF (DNI con letra de control) y NIE (X/Y/Z + 7 digitos + letra).
  - CIF de sociedades (digito/letra de control con algoritmo oficial).
  - IBAN (modulo 97, ISO 13616), con la longitud de cada pais del registro.
  - Coherencia aritmetica de importes (base + IVA = total).
"""

from __future__ import annotations

import math
import re

DNI_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
CIF_ORG_LETTERS = "ABCDEFGHJNPQRSUVW"
CIF_LETTER_CONTROL = "JABCDEFGHI"
# Longitud del IBAN de cada pais: los 89 con ficha propia en el registro de IBAN de
# SWIFT (version 101). Es la unica tabla: la usan validate_iban y el patron con el que
# extraction.py busca el IBAN en la factura. De un pais que no esta aqui no se sabe la
# longitud: se le busca con el patron generico y solo se le pide el modulo 97.
IBAN_LENGTHS = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22,
    "BH": 22, "BI": 27, "BR": 29, "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24,
    "DE": 22, "DJ": 27, "DK": 18, "DO": 28, "EE": 20, "EG": 29, "ES": 24, "FI": 18,
    "FK": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27,
    "GT": 28, "HN": 28, "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26,
    "IT": 27, "JO": 30, "KW": 30, "KZ": 20, "LB": 28, "LC": 32, "LI": 21, "LT": 20,
    "LU": 20, "LV": 21, "LY": 25, "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MN": 20,
    "MR": 27, "MT": 31, "MU": 30, "NI": 28, "NL": 18, "NO": 15, "OM": 23, "PK": 24,
    "PL": 28, "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "RU": 33, "SA": 24,
    "SC": 31, "SD": 18, "SE": 24, "SI": 19, "SK": 24, "SM": 27, "SO": 23, "ST": 25,
    "SV": 28, "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
    "YE": 30,
}
# ISO 13616 fija el maximo en 34 caracteres. Sin este tope, una cadena larga
# de un pais no listado llega a int() con mas de 4300 digitos, que es el
# limite de conversion de Python 3.11+: ValueError en vez de "IBAN invalido".
IBAN_MAX_LENGTH = 34


def _clean(value: str) -> str:
    return re.sub(r"[\s\-.]", "", value or "").upper()


def validate_nif(value: str) -> bool:
    """Valida DNI (12345678Z) y NIE (X1234567L)."""
    v = _clean(value)
    if re.fullmatch(r"\d{8}[A-Z]", v):
        number = int(v[:8])
        return DNI_LETTERS[number % 23] == v[8]
    if re.fullmatch(r"[XYZ]\d{7}[A-Z]", v):
        number = int(str("XYZ".index(v[0])) + v[1:8])
        return DNI_LETTERS[number % 23] == v[8]
    return False


def validate_cif(value: str) -> bool:
    """Valida CIF de entidad juridica (p. ej. A58818501)."""
    v = _clean(value)
    if not re.fullmatch(rf"[{CIF_ORG_LETTERS}]\d{{7}}[0-9A-J]", v):
        return False
    digits = v[1:8]
    even_sum = sum(int(d) for d in digits[1::2])
    odd_sum = 0
    for d in digits[0::2]:
        doubled = int(d) * 2
        odd_sum += doubled // 10 + doubled % 10
    control = (10 - (even_sum + odd_sum) % 10) % 10
    expected_digit = str(control)
    expected_letter = CIF_LETTER_CONTROL[control]
    if v[0] in "PQRSNW":  # entidades que exigen letra
        return v[8] == expected_letter
    if v[0] in "ABEH":  # entidades que exigen digito
        return v[8] == expected_digit
    return v[8] in (expected_digit, expected_letter)


def validate_tax_id(value: str) -> bool:
    """NIF, NIE o CIF."""
    return validate_nif(value) or validate_cif(value)


def validate_iban(value: str) -> bool:
    v = _clean(value)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]+", v):
        return False
    if len(v) > IBAN_MAX_LENGTH:
        return False
    country = v[:2]
    if country in IBAN_LENGTHS and len(v) != IBAN_LENGTHS[country]:
        return False
    rearranged = v[4:] + v[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


def validate_amounts(
    base: float | None, tax: float | None, total: float | None, tax_rate: float | None
) -> tuple[bool, list[str]]:
    """Comprueba la coherencia aritmetica de la factura (tolerancia 2 centimos)."""
    errors: list[str] = []
    if base is None or total is None:
        return False, ["Faltan importes para validar (base y/o total)"]
    values = (base, tax, total, tax_rate)
    if any(value is not None and not math.isfinite(value) for value in values):
        return False, ["Los importes y el tipo de IVA deben ser finitos"]
    if tax is not None and abs((base + tax) - total) > 0.02:
        errors.append(f"base + IVA != total ({base} + {tax} != {total})")
    if tax_rate is not None and abs(base * (1 + tax_rate / 100) - total) > 0.05:
        errors.append(f"base * (1 + {tax_rate}%) != total")
    if base < 0 or total < 0:
        errors.append("Importes negativos")
    return not errors, errors
