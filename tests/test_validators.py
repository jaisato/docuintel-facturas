import re

import pytest

from docuintel.validators import (
    IBAN_LENGTHS,
    IBAN_MAX_LENGTH,
    validate_amounts,
    validate_cif,
    validate_iban,
    validate_nif,
    validate_tax_id,
)

# Un IBAN de ejemplo de cada longitud del registro, de los 15 caracteres de Noruega
# a los 33 de Rusia. Todos pasan el modulo 97.
IBAN_DE_OTROS_PAISES = [
    "NO9386011117947",
    "BE68539007547034",
    "NL91ABNA0417164300",
    "SI56263300012039086",
    "AT611904300234573201",
    "CH9300762011623852957",
    "DE89370400440532013000",
    "GB29NWBK60161331926819",
    "IL620108000000099999999",
    "SE4550000000058398257466",
    "PT50000201231234567890154",
    "IS140159260076545510730339",
    "FR1420041010050500013M02606",
    "IT60X0542811101000000123456",
    "PL61109010140000071219812874",
    "BR1800360305000010009795493C1",
    "KW81CBKU0000000000001234560101",
    "MT84MALT011000012345MTLCAST001S",
    "LC55HEMM000100010012001200023015",
    "RU0204452560040702810412345678901",
]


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

    @pytest.mark.parametrize("iban", IBAN_DE_OTROS_PAISES, ids=lambda iban: iban[:2])
    def test_iban_de_otro_pais_con_la_longitud_del_registro(self, iban):
        assert IBAN_LENGTHS[iban[:2]] == len(iban)
        assert validate_iban(iban)

    def test_la_longitud_del_pais_cuenta_aunque_el_modulo_97_cuadre(self):
        # Un IBAN austriaco tiene 20 caracteres. Estos 24 pasan el modulo 97
        assert not validate_iban("AT1719043002345732010000")

    def test_iban_de_un_pais_que_no_esta_en_el_registro(self):
        # Marruecos usa el formato del IBAN sin estar en el registro: de su longitud
        # no se sabe nada y solo se le pide el modulo 97, como hasta ahora
        assert "MA" not in IBAN_LENGTHS
        assert validate_iban("MA64011519000001205000534921")
        assert not validate_iban("MA64011519000001205000534922")

    def test_la_tabla_de_longitudes_es_la_del_registro(self):
        # Version 101 del registro de IBAN de SWIFT: 89 paises con ficha propia
        assert len(IBAN_LENGTHS) == 89
        assert all(re.fullmatch(r"[A-Z]{2}", pais) for pais in IBAN_LENGTHS)
        assert min(IBAN_LENGTHS.values()) == IBAN_LENGTHS["NO"] == 15
        assert max(IBAN_LENGTHS.values()) == IBAN_LENGTHS["RU"] == 33
        assert max(IBAN_LENGTHS.values()) <= IBAN_MAX_LENGTH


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
