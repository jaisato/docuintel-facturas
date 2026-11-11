"""El OCR contra procesos de verdad: lo falso es el ejecutable, no la libreria.

Los tests de test_pipeline.py sustituyen pytesseract y pdf2image enteros, asi que no
ven lo que le llega al subproceso (su entorno, su plazo). Aqui pytesseract es el de
verdad y `tesseract` es un script de sh que deja escrito lo que recibe.
"""

import io
import os

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="los ejecutables de mentira son de sh")


def _ejecutable(directorio, nombre: str, cuerpo: str) -> str:
    ruta = directorio / nombre
    ruta.write_text("#!/bin/sh\n" + cuerpo, encoding="utf-8")
    ruta.chmod(0o755)
    return str(ruta)


def _imagen() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", (8, 8), color=255).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def tesseract_de_mentira(tmp_path, monkeypatch):
    """Instala como tesseract un script de sh con el cuerpo que se le pase.

    pytesseract lo llama como `tesseract <imagen> <salida> -l spa txt` y despues lee
    `<salida>.txt`: el script recibe la ruta de salida en `$2`.
    """
    import pytesseract

    def instalar(cuerpo: str) -> None:
        ruta = _ejecutable(tmp_path, "tesseract", cuerpo)
        monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", ruta)

    return instalar


@pytest.mark.parametrize(
    ("en_el_entorno", "esperado"),
    [(None, "1"), ("", "1"), ("4", "4")],
    ids=["sin-definir", "vacia", "definida"],
)
def test_tesseract_arranca_con_el_limite_de_hilos(
    tesseract_de_mentira, monkeypatch, en_el_entorno, esperado
):
    """OMP_THREAD_LIMIT llega al proceso de tesseract: 1, salvo que el entorno diga otro.

    Sin limite tesseract abre un hilo por nucleo (hasta cuatro) y, con la CPU acotada
    o repartida, una pagina trivial pasaba de 1,6 s a mas de 120 s.
    """
    from docuintel import ocr

    # setenv antes de delenv: monkeypatch restaura asi el entorno aunque el codigo lo cambie
    monkeypatch.setenv("OMP_THREAD_LIMIT", "antes")
    if en_el_entorno is None:
        monkeypatch.delenv("OMP_THREAD_LIMIT")
    else:
        monkeypatch.setenv("OMP_THREAD_LIMIT", en_el_entorno)
    tesseract_de_mentira('printf "hilos=%s" "$OMP_THREAD_LIMIT" > "$2.txt"\n')

    assert ocr.extract_text("escaneo.png", _imagen()) == f"hilos={esperado}"
