"""Parser de facturas espanolas: regex + normalizacion de formatos locales.

Extrae: numero de factura, fecha de emision, NIF/CIF de emisor y cliente,
base imponible, tipo y cuota de IVA, total e IBAN. Los importes aceptan
formato espanol (1.234,56) e internacional (1,234.56 / 1234.56).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date

from docuintel.validators import IBAN_LENGTHS, validate_iban, validate_tax_id

MONTHS_ES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}

# NIF, NIE o CIF, seguidos o con el guion con el que muchas facturas los imprimen: tras
# la letra de un CIF o de un NIE, o antes de la letra de control de un NIF o un NIE
# ("B-65410011", "12345678-Z", "X-1234567-L").
TAX_ID_PATTERN = r"(?:[A-HJNP-SUW]-?\d{7}[0-9A-J]|\d{8}-?[A-Z]|[XYZ]-?\d{7}-?[A-Z])"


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
    # Si `iban` es el IBAN de la factura (valida, o no valida pero es de cuerpo entero)
    # y no otro codigo que se le parece, como el CUPS de una factura de la luz o un
    # numero de pedido (ver _find_iban). No es un campo de la factura: lo usa el
    # pipeline para decidir la revision y no sale en to_dict().
    iban_is_whole: bool = False

    def to_dict(self) -> dict:
        data = asdict(self)
        del data["iban_is_whole"]
        return data


# Un importe sin decimales con separador de miles: "6.050", "1.234.567" o "1,234".
# Un solo tipo de separador, siempre seguido de tres digitos justos, y delante de uno
# a tres que no empiezan por cero ("0,125" si es un decimal). Leido como decimal,
# "Total: 6.050 €" eran 6,05 €, y con la base y la cuota leidas igual (5,00 y 1,05)
# las cuentas cuadraban: la factura pasaba sin revision con importes mil veces menores.
_THOUSANDS_ONLY = re.compile(r"-?[1-9]\d{0,2}([.,])\d{3}(?:\1\d{3})*")


def parse_amount(raw: str) -> float | None:
    """Convierte '1.234,56', '1,234.56', '1234.56' o '6.050' a float."""
    value = raw.strip().replace("€", "").replace("EUR", "").strip()
    value = re.sub(r"[^\d.,-]", "", value)
    # Un punto o una coma al final es puntuacion ("Total: 121,00."), no un separador:
    # con el, "121,00." se leia en formato anglosajon como 12100.
    value = value.rstrip(".,")
    if not value:
        return None
    if "," in value and "." in value:
        if value.rfind(",") > value.rfind("."):  # formato espanol 1.234,56
            value = value.replace(".", "").replace(",", ".")
        else:  # formato anglosajon 1,234.56
            value = value.replace(",", "")
    elif _THOUSANDS_ONLY.fullmatch(value):
        value = value.replace(".", "").replace(",", "")
    elif "," in value:
        value = value.replace(",", ".")
    try:
        return round(float(value), 2)
    except ValueError:
        return None


_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b")
# AAAA-MM-DD, la de muchos programas de facturacion; puede seguirle la hora ("T10:30").
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?!\d)")
_LONG_DATE = re.compile(r"\b(\d{1,2})\s+de\s+([a-zA-Z]+)\s+de\s+(\d{4})\b", re.IGNORECASE)
# La etiqueta de la fecha de expedicion: "Fecha de emision", "Fecha emision factura",
# "Fecha de expedicion", "Fecha (de la) factura", "Invoice date". Las otras fechas de
# una factura (vencimiento, periodo de facturacion, lectura, pedido) llevan la suya.
_ISSUE_DATE_LABEL = re.compile(
    r"\b(?:fecha\s+(?:de\s+)?(?:(?:emisi[oó]n|expedici[oó]n)(?:\s+(?:de\s+)?(?:la\s+)?factura)?"
    r"|(?:la\s+)?factura)|(?:invoice|issue)\s+date)(?:\s*:)?\s*",
    re.IGNORECASE,
)
# "Fecha:" a secas: lo siguiente, si ninguna fecha lleva la etiqueta de la de expedicion.
_DATE_LABEL = re.compile(r"\bfecha(?:\s*:)?\s*", re.IGNORECASE)


def _iso_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _date_at(text: str, position: int) -> str | None:
    """La fecha que empieza justo en `position`, en ISO, si existe."""
    if match := _NUMERIC_DATE.match(text, position):
        return _iso_date(int(match[3]), int(match[2]), int(match[1]))
    if match := _ISO_DATE.match(text, position):
        return _iso_date(int(match[1]), int(match[2]), int(match[3]))
    if match := _LONG_DATE.match(text, position):
        month = MONTHS_ES.get(match[2].lower())
        return _iso_date(int(match[3]), month, int(match[1])) if month else None
    return None


def parse_date(text: str) -> str | None:
    """La fecha de emision de la factura, en formato ISO.

    Primero la que va tras su etiqueta ("Fecha de emision: 15/06/2026"), despues la
    que va tras "Fecha:" a secas y, si no hay ninguna, la primera fecha valida del
    texto (antes las numericas, luego las largas y, al final, las ISO, que tambien
    pueden ser un numero de pedido). Tomar siempre la primera daba el vencimiento o el
    principio del periodo de facturacion cuando se imprimen antes que ella, y la
    factura pasaba sin revision con la fecha (y el trimestre del IVA) de otra cosa.

    Una fecha que no existe se salta y se sigue buscando: antes salia tal cual
    ("31/02/2026" daba "2026-02-31", que no es una fecha ISO) o, si no pasaba la
    comprobacion de rangos, se dejaba de buscar en ese formato aunque hubiera otra
    fecha valida mas abajo.
    """
    text = _WHITESPACE_RUN.sub(" ", text)
    for label in (_ISSUE_DATE_LABEL, _DATE_LABEL):
        for match in label.finditer(text):
            iso = _date_at(text, match.end())
            if iso:
                return iso
    for pattern in (_NUMERIC_DATE, _LONG_DATE, _ISO_DATE):
        for match in pattern.finditer(text):
            iso = _date_at(text, match.start())
            if iso:
                return iso
    return None


# Como mucho 30 caracteres: ningun importe real los pasa, y con `+` la comprobacion
# NOT_PERCENT recorria de nuevo toda la tira de digitos en cada retroceso (coste
# cuadratico con un texto como "IVA: 111...1%").
AMOUNT = r"([\d.,]{1,30})\s*(?:€|EUR)?"
# Un numero seguido de "%" es un tipo, no un importe ("Tipo de IVA: 21%"). La
# comprobacion absorbe los digitos restantes para que el regex no retroceda a "2".
NOT_PERCENT = r"(?![\d.,]*\s*%)"
_WHITESPACE_RUN = re.compile(r"\s+")


def _iban_pattern() -> re.Pattern[str]:
    """El patron con el que se busca el IBAN, a partir de la tabla de longitudes.

    De un pais del registro se sabe cuanto mide su IBAN, y se busca justo eso, impreso
    de una de las dos maneras normales: seguido, o en grupos de cuatro con un espacio
    (o un salto de linea, si esta partido en dos) delante de cada uno y, cuando la
    longitud no es multiplo de cuatro, con el ultimo grupo mas corto: los 22 de
    "DE89 3704 0044 0532 0130 00". Ahi tiene que acabar. Lo que venga despues no es
    suyo, aunque sean cuatro letras tras un salto de linea ("...1332" y, debajo, "Tipo
    de IVA" daban un IBAN acabado en TIPO), y el principio de un codigo mas largo, como
    el identificador de acreedor de un recibo domiciliado, no es un IBAN.

    Detras va el patron generico, el que habia: de cuatro a siete grupos de cuatro,
    cada uno con espacio delante o sin el, o 24 caracteres seguidos. Con el se quedan
    los paises que no estan en la tabla y el IBAN de uno del registro que no esta
    impreso de esas dos maneras, que sale como salia.
    """
    countries: dict[int, list[str]] = {}
    for country, length in IBAN_LENGTHS.items():
        countries.setdefault(length, []).append(country)
    exact = []
    for length in sorted(countries):
        groups, rest = divmod(length - 4, 4)
        last_group = rf"\s[A-Z0-9]{{{rest}}}" if rest else ""
        in_groups = rf"(?:\s[A-Z0-9]{{4}}){{{groups}}}{last_group}"
        codes = "|".join(sorted(countries[length]))
        exact.append(rf"(?:{codes})\d{{2}}(?:{in_groups}|[A-Z0-9]{{{length - 4}}})")
    generic = r"[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){4,7}|[A-Z]{2}\d{22}"
    # Todas las ramas empiezan por dos letras y dos digitos: mirarlo antes ahorra probar
    # los 89 codigos de pais en cada palabra del texto, que triplicaba el coste.
    return re.compile(rf"\b(?=[A-Z]{{2}}\d{{2}})({'|'.join(exact)}|{generic})\b")


_IBAN = _iban_pattern()


def _trim_iban(iban: str) -> str:
    """El IBAN sin lo que el patron generico se lleva de mas, si su pais esta en la tabla.

    El patron generico tambien casa con lo que sigue al IBAN si son cuatro u ocho
    letras o digitos. A un IBAN del registro ya solo le pasa cuando eso va pegado a su
    ultimo caracter ("...0005 13321234"), porque entonces no acaba donde dice la tabla
    y lo recoge el generico: lo que pase de la longitud de su pais no es suyo. De un
    pais cuya longitud no se conoce no se quita nada.
    """
    length = IBAN_LENGTHS.get(iban[:2])
    return iban[:length] if length and len(iban) > length else iban


# Candidatos a IBAN que se miran en un texto. Una factura trae un punado; un fichero
# hecho a proposito puede traer cientos de miles que no validan, y cada uno cuesta una
# vuelta del patron y un modulo 97 (1,4 s por MB sin este tope; con el, milisegundos).
MAX_IBAN_CANDIDATES = 1000


def _find_iban(text: str) -> tuple[str | None, bool]:
    """El IBAN del texto y si es de cuerpo entero. Los candidatos se recorren en orden:

    - Si valida (longitud de su pais y modulo 97), es el IBAN.
    - Si no valida y es de cuerpo entero (de un pais del registro y con al menos su
      longitud: ver _is_whole_iban), es el IBAN de la factura con una errata. No se
      cambia por otro que valide mas abajo, que puede ser el del cliente: un IBAN
      equivocado que valida es lo peor que puede salir, porque no lo revisa nadie.
      Solo se sigue mirando dentro de su tramo, por si es un codigo pegado delante del
      IBAN de verdad, y si no aparece ahi sale el, tal como esta impreso, y lo marca
      el validador.
    - Si no valida y no es de cuerpo entero, es otro codigo y se salta: el CUPS de una
      factura de la luz (20 caracteres que empiezan por ES), un identificador de
      acreedor, un ISIN o un numero de pedido. Se sigue desde el caracter siguiente a
      su principio, no desde su final, porque el patron generico puede haberlo pegado
      a los primeros grupos del IBAN de verdad.

    Si el texto se acaba sin ninguno de los dos, sale el primer candidato, como antes.

    Lo segundo que devuelve distingue los dos casos en que sale algo que no valida: el
    IBAN de la factura con una errata (True) u otro codigo, el primer candidato (False).
    """
    first = suspect = None
    suspect_end = 0
    position = 0
    for _ in range(MAX_IBAN_CANDIDATES):
        match = _IBAN.search(text, position)
        if match is None or (suspect is not None and match.start() >= suspect_end):
            break
        candidate = _trim_iban(re.sub(r"\s", "", match[1]))
        if validate_iban(candidate):
            return candidate, True
        if first is None:
            first = candidate
        if suspect is None and _is_whole_iban(match[1]):
            suspect, suspect_end = candidate, match.end()
        position = match.start() + 1
    return (suspect, True) if suspect else (first, False)


def _is_whole_iban(matched: str) -> bool:
    """Lo casado es un IBAN de cuerpo entero: el de un pais del registro, con al menos
    la longitud de ese pais, y que empieza como se imprime un IBAN.

    Lo ultimo es porque con la longitud no basta. El patron generico pega el CUPS (20
    caracteres seguidos) a la palabra de cuatro letras de la linea siguiente, "IBAN"
    sin ir mas lejos, y suman los 24 de un IBAN espanol; eso no es un IBAN con una
    errata. Un IBAN empieza por un grupo de cuatro, si va en grupos, o lleva todos sus
    caracteres seguidos; un codigo mas corto pegado a otra palabra, ni lo uno ni lo otro.
    """
    printed = re.sub(r"\s", "", matched)
    length = IBAN_LENGTHS.get(printed[:2])
    if not length or len(printed) < length:
        return False
    first_block = len(matched.split(maxsplit=1)[0])
    return first_block == 4 or first_block >= length


def _tax_ids(text: str, number_span: tuple[int, int] | None = None) -> list[str]:
    """Los NIF/NIE/CIF del texto, sin repetir, en orden y sin guiones.

    Sin el guion, "CIF: B-65410011" no se reconocia: faltaba el del emisor o, peor,
    el NIF del cliente, impreso seguido, pasaba a ser el del emisor y validaba. Con
    guion tambien se escriben numeros de factura o de pedido ("P-12345678"), asi que
    uno con guion solo cuenta si valida; uno seguido sale aunque no valide, como hasta
    ahora, y lo marca el validador.

    El numero de la factura (`number_span`, donde esta en `text`) no es ninguno de los
    dos, aunque tenga la forma de un CIF y valide por casualidad ("F-20260147"), ni lo
    es un trozo suyo ("2026-B-65410011": con saltar solo el numero entero, ese trozo
    salia como NIF del emisor y el del emisor pasaba a ser el del cliente). Se salta lo
    que cae en su tramo y, por su valor, el numero entero alla donde se repita, como
    en el pie de pagina.
    """
    upper = text.upper()
    skip, skip_start, skip_end = "", 0, 0
    if number_span:
        # El tramo, en `upper`: upper() alarga algunos caracteres (la ligadura "fi" de
        # un PDF, U+FB01, pasa a "FI"), asi que las posiciones de `text` no valen tal cual.
        number = text[number_span[0] : number_span[1]].upper()
        skip_start = len(text[: number_span[0]].upper())
        skip_end = skip_start + len(number)
        skip = number.replace("-", "")
    tax_ids = []
    for match in re.finditer(rf"\b{TAX_ID_PATTERN}\b", upper):
        printed = match[0]
        tax_id = printed.replace("-", "")
        if tax_id == skip or (match.start() < skip_end and match.end() > skip_start):
            continue
        if tax_id == printed or validate_tax_id(tax_id):
            tax_ids.append(tax_id)
    return list(dict.fromkeys(tax_ids))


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
        number = re.search(
            # La fecha de la factura no es su numero: "Fecha factura: 15/06/2026" (o
            # "Vencimiento factura: ...") encima del numero salia como numero.
            r"(?<!fecha )(?<!fecha de )(?<!fecha de la )"
            r"(?:factura(?:\s+(?:simplificada|rectificativa|proforma))?|invoice)"
            # "número" y "núm." con su tilde, como se escriben.
            r"\s*(?:n[ºo°.:]*|n[uú]m\.?:?|n[uú]mero:?|#)?\s*[:\s]\s*"
            r"(?!\d{1,2}[/\-]\d{1,2}[/\-]\d{2}(?:\d{2})?(?![A-Z0-9\-/_]))"
            # Ni un importe: de "Total factura: 121,00" salia "121".
            r"(?![A-Z0-9\-/_]*[.,]\d)"
            # Con al menos un digito: "Factura simplificada/rectificativa" no es un numero
            r"((?=[A-Z0-9\-/_]*\d)[A-Z0-9][A-Z0-9\-/_]{1,24})",
            text,
            flags=re.IGNORECASE,
        )
        fields.invoice_number = number[1] if number else None
        fields.issue_date = parse_date(text)

        unique_ids = _tax_ids(text, number.span(1) if number else None)
        if unique_ids:
            fields.emitter_tax_id = unique_ids[0]
        if len(unique_ids) > 1:
            fields.customer_tax_id = unique_ids[1]

        base_raw = self._search(text, rf"base\s+imponible\s*[:\s]\s*{AMOUNT}")
        if not base_raw:
            base_raw = self._search(text, rf"\bsub[\s-]?total\s*[:\s]\s*{AMOUNT}")
        fields.base_amount = parse_amount(base_raw) if base_raw else None

        # "IVA" como palabra: sin el \b casaba al final de "activa", "alternativa" o
        # "definitiva", y en una factura de la luz "Energia activa: 350 kWh" salia
        # como cuota de IVA.
        rate_raw = self._search(text, r"\bIVA\s*[:(]?\s*(\d{1,2}(?:[.,]\d{1,2})?)\s*%")
        fields.tax_rate = parse_amount(rate_raw) if rate_raw else None

        tax_raw = self._search(
            text,
            rf"\b(?:cuota\s+)?IVA(?:\s*\(?\s*\d{{1,2}}(?:[.,]\d{{1,2}})?\s*%\s*\)?)?\s*[:\s]\s*"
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
        fields.iban, fields.iban_is_whole = _find_iban(original.upper())
        return fields

    @staticmethod
    def _search(text: str, pattern: str) -> str | None:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        return match[1].strip() if match else None
