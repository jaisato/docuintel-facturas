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
