import pytest

from docuintel.extraction import InvoiceParser, parse_amount, parse_date


class TestParseAmount:
    def test_formato_espanol(self):
        assert parse_amount("1.234,56") == 1234.56

    def test_formato_anglosajon(self):
        assert parse_amount("1,234.56") == 1234.56

    def test_simple_con_moneda(self):
        assert parse_amount("500,00 €") == 500.0

    def test_invalido(self):
        assert parse_amount("abc") is None


class TestParseDate:
    def test_dd_mm_yyyy(self):
        assert parse_date("Fecha: 15/06/2026") == "2026-06-15"

    def test_con_guiones(self):
        assert parse_date("1-7-2026") == "2026-07-01"

    def test_formato_largo_espanol(self):
        assert parse_date("emitida el 15 de julio de 2026") == "2026-07-15"

    def test_sin_fecha(self):
        assert parse_date("sin fechas aqui") is None


class TestInvoiceParser:
    def test_factura_completa(self, sample_invoice_text):
        fields = InvoiceParser().parse(sample_invoice_text)
        assert fields.invoice_number == "2026-0147"
        assert fields.issue_date == "2026-06-15"
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id == "B65410011"
        assert fields.base_amount == 5000.0
        assert fields.tax_rate == 21.0
        assert fields.tax_amount == 1050.0
        assert fields.total_amount == 6050.0
        assert fields.iban == "ES9121000418450200051332"

    def test_texto_sin_datos(self):
        fields = InvoiceParser().parse("Esto es un correo sin informacion fiscal.")
        assert fields.invoice_number is None
        assert fields.total_amount is None

    def test_subtotal_no_se_confunde_con_total(self):
        texto = (
            "Factura n: 2026-0999\n"
            "Subtotal: 1.000,00 €\n"
            "IVA (21%): 210,00 €\n"
            "Total: 1.210,00 €\n"
        )
        fields = InvoiceParser().parse(texto)
        assert fields.base_amount == 1000.0
        assert fields.tax_amount == 210.0
        assert fields.total_amount == 1210.0

    def test_sub_total_con_espacio_tampoco_se_confunde_con_total(self):
        # El OCR suele separar «Sub total» en dos palabras
        texto = "Sub total: 1.000,00\nIVA (21%): 210,00\nTotal: 1.210,00"
        fields = InvoiceParser().parse(texto)
        assert fields.base_amount == 1000.0
        assert fields.total_amount == 1210.0

    def test_tipo_de_iva_no_se_toma_como_cuota(self):
        texto = (
            "Factura nº: F-2026-12\n"
            "Base imponible: 1.000,00 €\n"
            "Tipo de IVA: 21%\n"
            "Cuota IVA: 210,00 €\n"
            "Total: 1.210,00 €\n"
        )
        fields = InvoiceParser().parse(texto)
        assert fields.tax_rate == 21.0
        assert fields.tax_amount == 210.0

    def test_total_a_pagar_e_iva_incluido(self):
        a_pagar = InvoiceParser().parse("Subtotal: 100,00\nIVA (21%): 21,00\nTotal a pagar: 121,00")
        assert a_pagar.total_amount == 121.0
        incluido = InvoiceParser().parse("Total (IVA incluido): 60,50 €")
        assert incluido.total_amount == 60.5

    def test_tipo_de_factura_no_es_su_numero(self):
        assert InvoiceParser().parse("Factura simplificada\nTotal: 5,00").invoice_number is None
        simplificada = InvoiceParser().parse("Factura simplificada nº: FS-0012\nTotal: 5,00")
        assert simplificada.invoice_number == "FS-0012"

    def test_campos_separados_por_varios_espacios_y_saltos_de_linea(self):
        texto = (
            "Factura nº:\n\n   F-77\nSub   total:   100,00\n"
            "IVA (21%):\t\t21,00\nTotal:\n 121,00"
        )
        fields = InvoiceParser().parse(texto)
        assert fields.invoice_number == "F-77"
        assert fields.base_amount == 100.0
        assert fields.tax_amount == 21.0
        assert fields.total_amount == 121.0


@pytest.mark.parametrize("separador", ["\r\n", "\n\n", "\n \n", "   "])
def test_el_iban_no_absorbe_la_palabra_que_le_sigue(separador):
    """El patron del IBAN admite un solo espacio entre grupos: con las tiras de
    espacios reducidas a uno, un salto CRLF o una linea en blanco dejaban de
    separarlo de la linea siguiente y "Tipo" pasaba a ser el final del IBAN."""
    texto = f"IBAN: ES91 2100 0418 4502 0005 1332{separador}Tipo de IVA: 21%"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051332"


@pytest.mark.parametrize(
    "tras_el_iban",
    [
        "\nTipo de IVA: 21%",  # un solo salto de linea
        " Pago a 30 dias",  # en la misma linea
        "\nSubtotal: 100,00",  # ocho letras: dos grupos de mas
        "\n2026 Nota: sin recargo",  # un numero y una palabra
        "\nBBVA oficina 0182",
    ],
)
@pytest.mark.parametrize("impreso", ["ES91 2100 0418 4502 0005 1332", "ES9121000418450200051332"])
def test_el_iban_espanol_acaba_en_sus_24_caracteres(impreso, tras_el_iban):
    """El patron tambien casa con lo que sigue al IBAN si son cuatro u ocho letras o
    digitos tras un solo espacio o salto de linea: el IBAN salia con "TIPO" detras."""
    texto = f"IBAN: {impreso}{tras_el_iban}"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051332"


def test_un_iban_con_una_errata_sale_como_esta_impreso():
    """No valida, pero es lo que pone la factura: lo marca el validador, no el parser."""
    texto = "IBAN: ES91 2100 0418 4502 0005 1333\nTipo de IVA: 21%"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051333"


def test_un_iban_de_un_pais_sin_longitud_conocida_no_se_recorta():
    # Polonia: 28 caracteres, mas que los 24 de uno espanol
    texto = "IBAN: PL61 1090 1014 0000 0712 1981 2874\n\nGracias por su confianza"
    assert InvoiceParser().parse(texto).iban == "PL61109010140000071219812874"


def test_texto_hostil_no_dispara_el_coste_de_las_regex():
    """Un fichero pequeno no puede ocupar el worker minutos en el motor de regex.

    Antes del arreglo, la primera entrada costaba ~25 s (cubico en los espacios), la
    segunda ~15 s y la tercera ~10 s (cuadraticos); el motor de `re` no atiende el
    limite blando de Celery mientras casa.
    """
    import time

    hostiles = [
        "factura" + " " * 1500 + "!",
        "IVA: " + "1" * 100_000 + "%",
        "total" + " " * 30_000 + "!",
    ]
    parser = InvoiceParser()
    inicio = time.perf_counter()
    for texto in hostiles:
        parser.parse(texto)
    assert time.perf_counter() - inicio < 2.0
