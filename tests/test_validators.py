import pytest

from docuintel.validators import (
    validate_amounts,
    validate_cif,
    validate_iban,
    validate_nif,
    validate_tax_id,
)


class TestNif:
    def test_dni_valido(self):
        assert validate_nif("12345678Z")

    def test_dni_letra_incorrecta(self):
        assert not validate_nif("12345678A")

    def test_nie_valido(self):
        assert validate_nif("X1234567L")

    def test_nie_invalido(self):
        assert not validate_nif("X1234567T")

    def test_formatos_con_guiones_y_espacios(self):
        assert validate_nif("12345678-Z")
        assert validate_nif("12345678 z")

    @pytest.mark.parametrize("value", ["", "1234567Z", "123456789Z", "ABCDEFGHZ", None])
    def test_entradas_malformadas(self, value):
        assert not validate_nif(value or "")


class TestCif:
    def test_cif_valido_con_digito(self):
        assert validate_cif("A58818501")

    def test_cif_control_incorrecto(self):
        assert not validate_cif("A58818502")

    def test_cif_formato_invalido(self):
        assert not validate_cif("158818501")

    def test_tax_id_acepta_nif_y_cif(self):
        assert validate_tax_id("12345678Z")
        assert validate_tax_id("A58818501")
        assert not validate_tax_id("00000000X")


class TestIban:
    def test_iban_es_valido(self):
        assert validate_iban("ES9121000418450200051332")

    def test_iban_con_espacios(self):
        assert validate_iban("ES91 2100 0418 4502 0005 1332")

    def test_iban_checksum_incorrecto(self):
        assert not validate_iban("ES9121000418450200051333")

    def test_iban_longitud_incorrecta_para_es(self):
        assert not validate_iban("ES912100041845020005133")


class TestAmounts:
    def test_coherentes(self):
        ok, errors = validate_amounts(5000.0, 1050.0, 6050.0, 21.0)
        assert ok and not errors

    def test_base_mas_iva_no_cuadra(self):
        ok, errors = validate_amounts(5000.0, 1000.0, 6050.0, None)
        assert not ok
        assert any("base + IVA" in e for e in errors)

    def test_faltan_importes(self):
        ok, errors = validate_amounts(None, None, 100.0, None)
        assert not ok


@pytest.mark.parametrize("position", range(4))
@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf")])
def test_amount_validation_rejects_non_finite_values(position, invalid):
    values = [100.0, 21.0, 121.0, 21.0]
    values[position] = invalid
    ok, errors = validate_amounts(*values)
    assert not ok
    assert errors


def test_iban_demasiado_largo_es_invalido_no_excepcion():
    """ISO 13616 corta en 34: sin el tope, int() revienta pasados 4300 digitos."""
    assert validate_iban("ZZ00" + "A" * 5000) is False
