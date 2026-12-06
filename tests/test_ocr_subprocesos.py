"""El OCR contra procesos de verdad: lo falso es el ejecutable, no la libreria.

Los tests de test_pipeline.py sustituyen pytesseract y pdf2image enteros, asi que no
ven lo que le llega al subproceso (su entorno, su plazo). Aqui pytesseract y pdf2image
son los de verdad, y `tesseract`, `pdfinfo` y `pdftoppm` son scripts de sh que dejan
escrito lo que reciben o tardan lo que se les diga.
"""

import io
import os
import time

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


# Lo que escriben los de verdad para un PDF de una pagina A4: pdfinfo con rango de
# paginas, y pdftoppm un PGM (aqui de 1 x 1) por su salida estandar.
PDFINFO = r"""printf 'Pages:          1\nPage    1 size:  595 x 842 pts (A4)\n'""" + "\n"
PDFTOPPM = r"""printf 'P5\n1 1\n255\n\001'""" + "\n"
ANOTAR = 'echo "$*" >> "$0.log"\n'


@pytest.fixture
def poppler_de_mentira(tmp_path, monkeypatch):
    """Pone por delante en el PATH un pdfinfo y un pdftoppm de sh que anotan sus argumentos.

    Devuelve una funcion para instalarlos (con otro cuerpo, si se quiere) y otra que
    dice con que argumentos se llamo a cada uno.
    """

    def instalar(pdfinfo: str = PDFINFO, pdftoppm: str = PDFTOPPM) -> None:
        _ejecutable(tmp_path, "pdfinfo", ANOTAR + pdfinfo)
        _ejecutable(tmp_path, "pdftoppm", ANOTAR + pdftoppm)
        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def llamadas(nombre: str) -> list[str]:
        registro = tmp_path / f"{nombre}.log"
        return registro.read_text(encoding="utf-8").splitlines() if registro.exists() else []

    return instalar, llamadas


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


def test_el_ocr_de_pdf_no_llama_a_poppler_sin_plazo(
    poppler_de_mentira, tesseract_de_mentira, monkeypatch
):
    """Cada llamada a poppler lleva su plazo: no hay ninguna que pueda quedarse colgada.

    convert_from_bytes de pdf2image ejecutaba por su cuenta, sin plazo, un `pdfinfo`
    sin rango de paginas y un `pdftoppm -v`. Aqui esas dos llamadas tardarian 6 s
    cada una, el doble del plazo; las que si se hacen responden al momento.
    """
    from docuintel import ocr

    instalar, llamadas = poppler_de_mentira
    instalar(
        pdfinfo='case " $* " in *" -l "*) ;; *) sleep 6 ;; esac\n' + PDFINFO,
        pdftoppm='case " $* " in *" -v "*) sleep 6 ;; esac\n' + PDFTOPPM,
    )
    tesseract_de_mentira('printf "texto de la pagina" > "$2.txt"\n')
    monkeypatch.setattr(ocr, "OCR_SUBPROCESS_TIMEOUT_SECONDS", 3)

    inicio = time.monotonic()
    assert ocr._ocr_pdf(b"%PDF-1.4 de mentira", "spa", 1) == "texto de la pagina"
    assert time.monotonic() - inicio < 5

    (a_pdfinfo,) = llamadas("pdfinfo")
    (a_pdftoppm,) = llamadas("pdftoppm")
    assert a_pdfinfo.endswith(".pdf -f 1 -l 1")
    assert a_pdftoppm.startswith("-r 300 -gray -cropbox -f 1 -l 1 ")
    # Los dos leen el mismo temporal
    assert a_pdftoppm.split()[-1] == a_pdfinfo.split()[0]


@pytest.mark.parametrize("colgado", ["pdfinfo", "pdftoppm"])
def test_un_poppler_colgado_se_mata_al_agotar_el_plazo(
    poppler_de_mentira, tesseract_de_mentira, monkeypatch, colgado
):
    from pdf2image.exceptions import PDFPopplerTimeoutError

    from docuintel import ocr
    from docuintel.processing import public_error

    instalar, _ = poppler_de_mentira
    instalar(**{colgado: "exec sleep 6\n"})
    tesseract_de_mentira('printf "texto" > "$2.txt"\n')
    monkeypatch.setattr(ocr, "OCR_SUBPROCESS_TIMEOUT_SECONDS", 0.5)

    inicio = time.monotonic()
    with pytest.raises(PDFPopplerTimeoutError) as info:
        ocr._ocr_pdf(b"%PDF-1.4 de mentira", "spa", 1)
    assert time.monotonic() - inicio < 5
    assert public_error(info.value) == "Tiempo de procesado agotado"


def test_un_tesseract_que_agota_el_plazo_deja_el_documento_en_tiempo_agotado(
    client, tesseract_de_mentira, monkeypatch
):
    """pytesseract mata a tesseract al agotar el plazo, pero lo cuenta con un RuntimeError
    generico: el documento salia con «Error interno» en vez de con el motivo."""
    from docuintel import ocr

    tesseract_de_mentira("exec sleep 6\n")
    monkeypatch.setattr(ocr, "OCR_SUBPROCESS_TIMEOUT_SECONDS", 0.5)

    inicio = time.monotonic()
    subida = client.post("/documents", files={"file": ("escaneo.png", _imagen(), "image/png")})
    assert time.monotonic() - inicio < 5
    documento = client.get(f"/documents/{subida.json()['document_id']}").json()
    assert (documento["status"], documento["error"]) == ("error", "Tiempo de procesado agotado")


def test_un_tesseract_que_falla_no_se_confunde_con_un_plazo_agotado(tesseract_de_mentira):
    from docuintel import ocr
    from docuintel.processing import public_error

    tesseract_de_mentira('echo "Error opening data file: timeout.traineddata" >&2\nexit 1\n')
    with pytest.raises(RuntimeError) as info:
        ocr.extract_text("escaneo.png", _imagen())
    assert not isinstance(info.value, ocr.TesseractTimeoutError)
    assert public_error(info.value) == "Error interno procesando el documento"


def test_un_pdf_que_poppler_no_puede_abrir_es_un_pdf_danado(
    poppler_de_mentira, tesseract_de_mentira
):
    """pypdf recompone un PDF sin /Root en el trailer y, sin texto, lo manda al OCR; ahi
    pdfinfo no da sus paginas y pdf2image lanza PDFPageCountError. El documento salia con
    «Error interno procesando el documento», como si fallara el servidor."""
    from pdf2image.exceptions import PDFPageCountError

    from docuintel import ocr
    from docuintel.processing import public_error

    instalar, _ = poppler_de_mentira
    # Lo que escribe el pdfinfo de verdad con ese PDF: nada por la salida estandar.
    instalar(pdfinfo='echo "Syntax Error: Couldn\'t find trailer dictionary" >&2\nexit 1\n')
    tesseract_de_mentira('printf "texto" > "$2.txt"\n')

    with pytest.raises(PDFPageCountError) as info:
        ocr._ocr_pdf(b"%PDF-1.4 de mentira", "spa", 1)
    assert public_error(info.value) == "PDF ilegible o danado"


def test_sin_poppler_el_ocr_de_pdf_no_esta_disponible(tmp_path, monkeypatch):
    from pdf2image.exceptions import PDFInfoNotInstalledError

    from docuintel import ocr
    from docuintel.processing import public_error

    # Un PATH sin pdfinfo ni pdftoppm.
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PDFInfoNotInstalledError) as info:
        ocr._ocr_pdf(b"%PDF-1.4 de mentira", "spa", 1)
    assert public_error(info.value) == "OCR no disponible en el servidor"
