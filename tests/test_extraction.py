import pytest

from docuintel.extraction import MAX_IBAN_CANDIDATES, InvoiceParser, parse_amount, parse_date
from docuintel.validators import IBAN_LENGTHS, validate_iban


class TestParseAmount:
    def test_formato_espanol(self):
        assert parse_amount("1.234,56") == 1234.56

    def test_formato_anglosajon(self):
        assert parse_amount("1,234.56") == 1234.56

    def test_simple_con_moneda(self):
        assert parse_amount("500,00 €") == 500.0

    def test_invalido(self):
        assert parse_amount("abc") is None

    @pytest.mark.parametrize(
        ("impreso", "importe"),
        [
            ("6.050 €", 6050.0),
            ("1.234.567", 1234567.0),
            ("1,234", 1234.0),
            ("1,234,567", 1234567.0),
        ],
    )
    def test_separador_de_miles_sin_decimales(self, impreso, importe):
        """Un solo separador seguido de tres digitos es el de miles: ningun importe
        lleva tres decimales. Antes "6.050 €" eran 6,05 y "1.234.567" no se leia."""
        assert parse_amount(impreso) == importe

    @pytest.mark.parametrize(
        ("impreso", "importe"),
        [("12,50", 12.5), ("1.5", 1.5), ("0,125", 0.12), ("1234.56", 1234.56)],
    )
    def test_los_decimales_siguen_siendo_decimales(self, impreso, importe):
        assert parse_amount(impreso) == importe

    @pytest.mark.parametrize(
        ("impreso", "importe"),
        [("121,00.", 121.0), ("1.210,00.", 1210.0), ("6.050,", 6050.0)],
    )
    def test_la_puntuacion_detras_del_importe_no_es_un_separador(self, impreso, importe):
        """Con el punto final, "121,00." se leia en formato anglosajon como 12100 y
        "1.210,00." no se leia."""
        assert parse_amount(impreso) == importe


class TestParseDate:
    def test_dd_mm_yyyy(self):
        assert parse_date("Fecha: 15/06/2026") == "2026-06-15"

    def test_con_guiones(self):
        assert parse_date("1-7-2026") == "2026-07-01"

    def test_formato_largo_espanol(self):
        assert parse_date("emitida el 15 de julio de 2026") == "2026-07-15"

    def test_sin_fecha(self):
        assert parse_date("sin fechas aqui") is None

    @pytest.mark.parametrize(
        "texto", ["31/02/2026", "29/02/2025", "45 de julio de 2026", "31 de abril de 2026"]
    )
    def test_una_fecha_que_no_existe_no_sale(self, texto):
        """Salia tal cual: "31/02/2026" daba "2026-02-31", que no es una fecha ISO."""
        assert parse_date(texto) is None

    def test_el_29_de_febrero_de_un_bisiesto_si_existe(self):
        assert parse_date("29/02/2024") == "2024-02-29"

    @pytest.mark.parametrize(
        "texto",
        [
            "Ref. 45/12/2026\nFecha: 15/06/2026",
            "Lote 99 de julio de 2026, emitida el 15 de junio de 2026",
        ],
    )
    def test_tras_una_fecha_imposible_se_sigue_buscando(self, texto):
        """Si la primera no pasaba la comprobacion se dejaba de buscar en su formato."""
        assert parse_date(texto) == "2026-06-15"

    @pytest.mark.parametrize(
        "texto",
        [
            "Periodo de facturacion: 01/05/2026 - 31/05/2026\nFecha de emision: 15/06/2026",
            "Vencimiento: 15/07/2026\nFecha factura: 15/06/2026",
            "Fecha de vencimiento: 15/07/2026\nFecha: 15/06/2026",
            "Fecha factura rectificada: 01/03/2026\nFecha de expedición: 15/06/2026",
            "Pedido del 01/06/2026\nFECHA EMISIÓN FACTURA: 15 de junio de 2026",
            "Lectura 31/05/2026. Fecha de la factura 15-06-2026",
            "Fecha de emision: 31/02/2026\nFecha de factura: 15/06/2026",
        ],
    )
    def test_la_fecha_de_emision_es_la_de_su_etiqueta(self, texto):
        """Salia la primera fecha del texto: el vencimiento, el principio del periodo de
        facturacion o la fecha del pedido, si se imprimian antes que ella."""
        assert parse_date(texto) == "2026-06-15"

    @pytest.mark.parametrize(
        ("texto", "fecha"),
        [
            ("Fecha: 2026-06-15", "2026-06-15"),
            ("Invoice date: 2026-06-15T10:30:00Z", "2026-06-15"),
            ("emitida 2026-06-15", "2026-06-15"),
            ("2026-02-30", None),
            ("Pedido 2026-06-150", None),
        ],
    )
    def test_fecha_iso(self, texto, fecha):
        """AAAA-MM-DD no se reconocia: la factura salia sin fecha o con otra."""
        assert parse_date(texto) == fecha

    def test_sin_etiqueta_una_iso_va_despues_de_las_demas(self):
        """Sin etiqueta, AAAA-MM-DD tambien puede ser un numero de pedido o de serie."""
        assert parse_date("Pedido 2026-06-01, emitida el 15 de junio de 2026") == "2026-06-15"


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

    def test_el_periodo_y_el_vencimiento_impresos_antes_no_son_la_fecha(
        self, sample_invoice_text
    ):
        encima = "Periodo de facturacion: 01/05/2026 - 31/05/2026\nVencimiento: 15/07/2026\n"
        assert InvoiceParser().parse(encima + sample_invoice_text).issue_date == "2026-06-15"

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

    def test_importes_sin_decimales_con_separador_de_miles(self):
        """Leidos como decimales (5,00 + 1,05 = 6,05) las cuentas cuadraban y la factura
        pasaba sin revision con importes mil veces menores."""
        texto = "Base imponible: 5.000 €\nIVA (21%): 1.050 €\nTotal: 6.050 €\n"
        fields = InvoiceParser().parse(texto)
        assert fields.base_amount == 5000.0
        assert fields.tax_amount == 1050.0
        assert fields.total_amount == 6050.0

    def test_iva_solo_como_palabra(self):
        """Palabras como "activa", "alternativa" o "definitiva" acaban en "iva": sin el
        limite de palabra el consumo de una factura de la luz salia como cuota de IVA y
        el descuento de una tarifa como su tipo."""
        texto = (
            "Energia activa: 350 kWh\n"
            "Tarifa alternativa 10% dto.\n"
            "Base imponible: 100,00 €\n"
            "IVA (21%): 21,00 €\n"
            "Total: 121,00 €\n"
        )
        fields = InvoiceParser().parse(texto)
        assert fields.tax_rate == 21.0
        assert fields.tax_amount == 21.0

    def test_total_a_pagar_e_iva_incluido(self):
        a_pagar = InvoiceParser().parse("Subtotal: 100,00\nIVA (21%): 21,00\nTotal a pagar: 121,00")
        assert a_pagar.total_amount == 121.0
        incluido = InvoiceParser().parse("Total (IVA incluido): 60,50 €")
        assert incluido.total_amount == 60.5

    def test_tipo_de_factura_no_es_su_numero(self):
        assert InvoiceParser().parse("Factura simplificada\nTotal: 5,00").invoice_number is None
        simplificada = InvoiceParser().parse("Factura simplificada nº: FS-0012\nTotal: 5,00")
        assert simplificada.invoice_number == "FS-0012"

    @pytest.mark.parametrize(
        "texto",
        [
            "Factura número: 2026-01",
            "FACTURA NÚMERO 2026-01",
            "Factura núm. 2026-01",
            "Factura Núm.: 2026-01",
        ],
    )
    def test_numero_y_num_con_tilde(self, texto):
        """Solo se aceptaban "numero" y "num." sin tilde: con ella no salia numero."""
        assert InvoiceParser().parse(texto).invoice_number == "2026-01"

    @pytest.mark.parametrize(
        "encima",
        [
            "Fecha factura: 15/06/2026",
            "Fecha de factura: 15 de junio de 2026",
            "Vencimiento factura: 15-07-26",
        ],
    )
    def test_la_fecha_de_la_factura_no_es_su_numero(self, encima):
        texto = f"{encima}\nNúmero factura: F-2026-001\nTotal: 121,00"
        assert InvoiceParser().parse(texto).invoice_number == "F-2026-001"

    def test_el_total_de_la_factura_no_es_su_numero(self):
        """De "Total factura: 121,00" salia "121" como numero de factura."""
        assert InvoiceParser().parse("Total factura: 121,00 €").invoice_number is None

    @pytest.mark.parametrize(
        ("impreso", "nif"),
        [
            ("CIF: B-65410011", "B65410011"),
            ("NIF: 12345678-Z", "12345678Z"),
            ("NIE: X-1234567-L", "X1234567L"),
        ],
    )
    def test_nif_nie_y_cif_con_guion(self, impreso, nif):
        """Con el guion con el que muchas facturas los imprimen no se reconocian."""
        assert InvoiceParser().parse(impreso).emitter_tax_id == nif

    def test_el_cif_del_emisor_con_guion_no_lo_tapa_el_nif_del_cliente(self):
        """Sin reconocer el del emisor, el NIF del cliente pasaba a ser el del emisor."""
        fields = InvoiceParser().parse("Emisor CIF: B-65410011\nCliente NIF: 12345678Z")
        assert fields.emitter_tax_id == "B65410011"
        assert fields.customer_tax_id == "12345678Z"

    def test_un_codigo_con_guion_que_no_valida_no_es_un_nif(self):
        fields = InvoiceParser().parse("Pedido: B-65410012\nCIF: A58818501")
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id is None

    @pytest.mark.parametrize("numero", ["F-20260147", "F20260147"])
    def test_el_numero_de_factura_no_es_un_nif(self, numero):
        """El numero "F20260147" tiene la forma de un CIF y su digito de control cuadra."""
        texto = f"Factura nº {numero}\nCIF: A58818501\nCliente: B-65410011"
        fields = InvoiceParser().parse(texto)
        assert fields.invoice_number == numero
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id == "B65410011"

    @pytest.mark.parametrize(
        "numero",
        [
            "2026-B-65410011",  # al final y con guion
            "2026-B65410011",  # al final y seguido
            "B-65410011-2026",  # al principio
            "B65410011-2026",
            "FA-B-65410011-01",  # en medio
            "FA-B65410011-01",
            "2026/B-65410011",
        ],
    )
    def test_un_cif_dentro_del_numero_de_factura_no_es_un_nif(self, numero):
        """Hay series que llevan dentro un CIF que valida. Solo se saltaba el numero
        entero, asi que ese trozo salia como NIF del emisor y el del emisor de verdad
        pasaba a ser el del cliente, que se perdia."""
        texto = f"Factura nº {numero}\nCIF emisor: A58818501\nCliente NIF: 12345678Z"
        fields = InvoiceParser().parse(texto)
        assert fields.invoice_number == numero
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id == "12345678Z"

    @pytest.mark.parametrize("numero", ["2026-12345678-Z", "2026-12345678Z", "26-X-1234567-L"])
    def test_un_nif_o_un_nie_dentro_del_numero_de_factura_tampoco(self, numero):
        texto = f"Factura nº {numero}\nCIF emisor: A58818501\nCliente CIF: B65410011"
        fields = InvoiceParser().parse(texto)
        assert fields.invoice_number == numero
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id == "B65410011"

    def test_el_tramo_del_numero_se_encuentra_con_ligaduras_delante(self):
        """El texto de un PDF trae ligaduras ("ﬁ" por "fi") y al pasarlo a mayusculas
        cada una ocupa dos letras: el tramo del numero se corre un sitio por cada una."""
        cabecera = " ".join(["Oﬁcina ﬁscal"] * 8)
        texto = (
            f"{cabecera}\nCIF emisor: A58818501\n"
            "Factura nº 2026-B-65410011\nCliente NIF: 12345678Z"
        )
        fields = InvoiceParser().parse(texto)
        assert fields.invoice_number == "2026-B-65410011"
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id == "12345678Z"

    def test_el_cif_del_numero_impreso_tambien_fuera_si_cuenta(self):
        """Lo que se salta es el trozo del numero de factura, no el CIF alla donde este."""
        texto = "Factura nº 2026-B-65410011\nCIF emisor: B65410011\nCliente NIF: 12345678Z"
        fields = InvoiceParser().parse(texto)
        assert fields.emitter_tax_id == "B65410011"
        assert fields.customer_tax_id == "12345678Z"

    def test_el_numero_de_factura_repetido_mas_abajo_tampoco_es_un_nif(self):
        """El numero se repite en el pie o en la referencia de pago: por eso se sigue
        saltando tambien por su valor, y no solo donde esta impreso tras "Factura"."""
        texto = "Factura nº F20260147\nCIF: A58818501\nPagina 1 de 2 - Factura F20260147"
        fields = InvoiceParser().parse(texto)
        assert fields.invoice_number == "F20260147"
        assert fields.emitter_tax_id == "A58818501"
        assert fields.customer_tax_id is None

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
    # Marruecos: 28 caracteres, mas que los 24 de uno espanol, y sin ficha en el
    # registro de IBAN (Polonia, el ejemplo anterior, ya esta en la tabla)
    texto = "IBAN: MA64 0115 1900 0001 2050 0053 4921\n\nGracias por su confianza"
    assert InvoiceParser().parse(texto).iban == "MA64011519000001205000534921"


def _iban_de(pais: str) -> str:
    """Un IBAN de ese pais: la longitud del registro y los digitos de control que tocan."""
    bban = ("1234567890" * 3)[: IBAN_LENGTHS[pais] - 4]
    numerico = "".join(str(int(caracter, 36)) for caracter in bban + pais + "00")
    return f"{pais}{98 - int(numerico) % 97:02d}{bban}"


def _en_grupos(iban: str) -> str:
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


@pytest.mark.parametrize("en_grupos", [True, False], ids=["en-grupos", "seguido"])
@pytest.mark.parametrize("pais", sorted(IBAN_LENGTHS))
def test_el_iban_de_cada_pais_del_registro_sale_entero_y_sin_lo_que_le_sigue(pais, en_grupos):
    """El patron solo casaba con 20, 24, 28 o 32 caracteres: un IBAN aleman (22) salia
    cortado a 20 o no salia, uno holandes (18) nunca, y uno austriaco (20) se llevaba
    la palabra siguiente porque el validador no sabia su longitud. Tras el IBAN va
    aqui lo que cabria en su ultimo grupo, o en uno de mas: de una a cuatro letras."""
    iban = _iban_de(pais)
    impreso = _en_grupos(iban) if en_grupos else iban
    for tras_el_iban in ["\nTipo de IVA: 21%", "\nBIC: CAIXESBBXXX", " de 30 dias", "\nA 30 dias"]:
        extraido = InvoiceParser().parse(f"IBAN: {impreso}{tras_el_iban}").iban
        assert extraido == iban, tras_el_iban
        assert validate_iban(extraido)


@pytest.mark.parametrize(
    ("impreso", "iban"),
    [
        ("DE89 3704 0044 0532 0130 00", "DE89370400440532013000"),  # ultimo grupo de dos
        ("FR14 2004 1010 0505 0001 3M02 606", "FR1420041010050500013M02606"),  # de tres
        ("PT50 0002 0123 1234 5678 9015 4", "PT50000201231234567890154"),  # de uno
        ("NL91ABNA0417164300", "NL91ABNA0417164300"),  # 18 caracteres, seguidos
        ("gb29 nwbk 6016 1331 9268 19", "GB29NWBK60161331926819"),  # en minusculas
        ("IT60 X054 2811 1010 0000 0123\n456", "IT60X0542811101000000123456"),  # en dos lineas
    ],
)
def test_el_iban_de_otro_pais_se_reconoce_con_el_ultimo_grupo_mas_corto(impreso, iban):
    texto = f"Transferencia a: {impreso}\nBIC: ABCDEFGH\nTotal: 121,00"
    assert InvoiceParser().parse(texto).iban == iban


def test_un_iban_de_otro_pais_con_una_errata_sale_como_esta_impreso():
    """Tampoco aqui lo arregla el parser: que no cuadra lo dice el modulo 97."""
    texto = "IBAN: DE89 3704 0044 0532 0130 01\nTipo de IVA: 21%"
    iban = InvoiceParser().parse(texto).iban
    assert iban == "DE89370400440532013001"
    assert not validate_iban(iban)


@pytest.mark.parametrize(
    ("impreso", "iban"),
    [
        ("ES91 2100 0418 4502 0005 13321234", "ES9121000418450200051332"),
        ("AT61 1904 3002 3457 32011234", "AT611904300234573201"),  # Austria no se recortaba
    ],
)
def test_lo_que_va_pegado_al_final_del_iban_se_recorta_a_la_longitud_de_su_pais(impreso, iban):
    """Sin un espacio detras el IBAN no acaba donde dice la tabla y lo recoge el patron
    generico, que se lleva un grupo de mas."""
    assert InvoiceParser().parse(f"IBAN: {impreso}\nTotal: 121,00").iban == iban


@pytest.mark.parametrize(
    "codigo",
    [
        "Incassant ID: NL89ZZZ011234567890",  # 19 caracteres: uno mas que un IBAN holandes
        "Creditor ID: BE68ZZZ0123456789",  # 17: uno mas que uno belga
    ],
)
def test_el_principio_de_un_codigo_mas_largo_no_es_un_iban(codigo):
    """El identificador de acreedor de un recibo domiciliado empieza como un IBAN de su
    pais. El IBAN tiene que acabar donde dice su longitud: si el codigo sigue, no lo es."""
    texto = f"{codigo}\nIBAN: ES91 2100 0418 4502 0005 1332\nTotal: 121,00"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051332"


def test_un_codigo_y_la_palabra_de_debajo_no_suman_un_iban():
    """Un NIF-IVA belga son doce caracteres, y con las cuatro letras de la palabra
    siguiente suma los 16 de un IBAN belga. En grupos, todos los grupos van separados;
    seguido, ninguno: doce caracteres juntos y cuatro aparte no son ni lo uno ni lo otro."""
    texto = "NIF-IVA: BE0373677674\nIBAN: ES91 2100 0418 4502 0005 1332\nTotal: 121,00"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051332"


@pytest.mark.parametrize("etiqueta", ["IBAN: ", "IBAN "])
@pytest.mark.parametrize(
    "encima",
    [
        "CUPS: ES0021000000123456AB",  # el de la luz: 20 caracteres que empiezan por ES
        "Identificador del acreedor: ES26000B12345678",  # el de un recibo domiciliado
        "ISIN: ES0113900J37",
        "Pedido: PO7354329655",
        "NIF-IVA: BE0333019200",
    ],
)
def test_un_codigo_impreso_encima_del_iban_no_sale_en_su_lugar(encima, etiqueta):
    """El patron generico se llevaba el codigo de la linea de encima, solo (el CUPS) o
    pegado a la palabra IBAN y a los primeros grupos del IBAN de verdad, y ese era el
    primer candidato. Ninguno de esos valida; el IBAN de debajo, si."""
    texto = f"{encima}\n{etiqueta}ES91 2100 0418 4502 0005 1332\nTotal: 121,00"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051332"


def test_el_parser_dice_si_lo_que_sale_es_el_iban_de_la_factura():
    """Lo que no valida puede ser el IBAN de la factura con una errata u otro codigo
    que se le parece. Con la longitud no basta para distinguirlos: el CUPS pegado a la
    palabra IBAN de la linea siguiente mide los 24 caracteres de un IBAN espanol."""
    parse = InvoiceParser().parse
    assert parse("IBAN: ES91 2100 0418 4502 0005 1332").iban_is_whole is True
    con_errata = parse("IBAN: ES91 2100 0418 4502 0005 1333")
    assert con_errata.iban == "ES9121000418450200051333"
    assert con_errata.iban_is_whole is True
    cups = parse("CUPS: ES0021000000123456AB")
    assert cups.iban == "ES0021000000123456AB"
    assert cups.iban_is_whole is False
    pegado = parse("CUPS: ES0021000000123456AB\nIBAN: ES91 **** **** **** **** 1332")
    assert len(pegado.iban) == 24
    assert pegado.iban_is_whole is False
    assert parse("Pago en efectivo").iban_is_whole is False
    # No es un campo de la factura: no llega ni a la BD ni a la API.
    assert "iban_is_whole" not in con_errata.to_dict()


def test_un_codigo_corto_encima_y_un_iban_valido_debajo():
    """Lo de encima empieza como un IBAN espanol y se queda en 20 caracteres: no es un
    IBAN con una errata, es otro codigo. Se salta y sale el IBAN de debajo."""
    texto = "Contrato: ES12 3456 7890 1234 5678\nCuenta: DE89 3704 0044 0532 0130 00"
    assert InvoiceParser().parse(texto).iban == "DE89370400440532013000"


@pytest.mark.parametrize(
    "encima",
    ["", "CUPS: ES0021000000123456AB\n"],
    ids=["sin-nada-encima", "con-un-cups-encima"],
)
def test_un_iban_con_una_errata_no_se_cambia_por_otro_que_valida_mas_abajo(encima):
    """Un IBAN de cuerpo entero que no valida es el de la factura, con una errata. El
    que valida mas abajo (el del cliente) no es el suyo: darlo por bueno seria lo peor
    que puede salir, porque no lo revisaria nadie."""
    texto = (
        f"{encima}IBAN: ES91 2100 0418 4502 0005 1333\n"
        "Cuenta del cliente: DE89 3704 0044 0532 0130 00\n"
    )
    iban = InvoiceParser().parse(texto).iban
    assert iban == "ES9121000418450200051333"
    assert not validate_iban(iban)


def test_un_codigo_pegado_delante_del_iban_no_lo_tapa():
    """Un NIF-IVA belga impreso en grupos y el primer grupo del IBAN suman los 16
    caracteres de un IBAN belga: es de cuerpo entero y no valida. El IBAN de verdad
    empieza dentro de su tramo, y ahi si se sigue mirando."""
    texto = "BE03 7367 7674 ES91 2100 0418 4502 0005 1332\nTotal: 121,00"
    assert InvoiceParser().parse(texto).iban == "ES9121000418450200051332"


def test_si_ningun_candidato_valida_sale_el_primero_tal_como_esta_impreso():
    """Como hasta ahora: un IBAN con una errata no desaparece, sale y lo marca el validador."""
    texto = "IBAN: ES91 2100 0418 4502 0005 1333\nCuenta: DE89 3704 0044 0532 0130 01"
    iban = InvoiceParser().parse(texto).iban
    assert iban == "ES9121000418450200051333"
    assert not validate_iban(iban)


def test_solo_se_miran_los_primeros_candidatos():
    """Con miles de candidatos que no validan (un fichero hecho a proposito: cada uno
    cuesta una vuelta del patron y un modulo 97) se deja de buscar y sale el primero."""
    no_valida = "Ref. XX12 3456 7890 1234 5678."  # 20 caracteres de un pais que no existe
    de_verdad = "IBAN: ES91 2100 0418 4502 0005 1332"

    pocos = "\n".join([no_valida] * (MAX_IBAN_CANDIDATES - 1) + [de_verdad])
    assert InvoiceParser().parse(pocos).iban == "ES9121000418450200051332"

    demasiados = "\n".join([no_valida] * MAX_IBAN_CANDIDATES + [de_verdad])
    assert InvoiceParser().parse(demasiados).iban == "XX123456789012345678"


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
