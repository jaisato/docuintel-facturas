"""Extraccion de texto por formato, con OCR como respaldo para escaneados.

Estrategia:
  1. `.txt`             -> decodificacion directa (util para demos y tests).
  2. `.pdf` con texto   -> pypdf (rapido, sin OCR).
  3. `.pdf` escaneado   -> poppler (pdfinfo, pdftoppm) + Tesseract (requiere binarios).
  4. `.png/.jpg/.tif`   -> Tesseract.
"""

from __future__ import annotations

import io
import math
import os
import subprocess
import tempfile
from itertools import islice
from pathlib import Path


class UnsupportedFormatError(ValueError):
    pass


class TesseractTimeoutError(RuntimeError):
    """tesseract no termino en OCR_SUBPROCESS_TIMEOUT_SECONDS y se le ha matado."""


# Imagenes que se pasan por OCR. «.tif» es la extension con la que guardan el TIFF la
# mayoria de escaneres y Windows: sin ella, el escaneo de una factura recibia un 415.
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
SUPPORTED_EXTENSIONS = {".txt", ".pdf"} | IMAGE_EXTENSIONS
# Decodificadores de Pillow que se aceptan para las imagenes subidas: los de las
# extensiones soportadas. Sin la lista, Image.open probaba todos los que trae
# Pillow (PSD, EPS, PCX, SGI...) con cualquier fichero renombrado a .png.
IMAGE_FORMATS = ("PNG", "JPEG", "TIFF")

OCR_DPI = 300
# Pixeles maximos de una pagina rasterizada (40 Mpx = 40 MB en escala de grises).
# Una A4 a 300 dpi son 8,7 Mpx y una A3 17,4 Mpx, pero un PDF de pocos KB puede
# declarar paginas de 5 x 5 m (200 pulgadas, el maximo del formato): a 300 dpi,
# 3.600 Mpx que pdftoppm intentaria reservar. Esas paginas se rasterizan a menos dpi.
MAX_OCR_PAGE_PIXELS = 40_000_000
# pdfinfo, pdftoppm y tesseract son subprocesos y todos corren con este plazo: al
# agotarlo se les mata. El limite blando de Celery interrumpe Python, pero no al
# subproceso, que seguia consumiendo CPU despues de que la tarea terminara.
OCR_SUBPROCESS_TIMEOUT_SECONDS = 120
# Hilos de OpenMP de cada proceso de tesseract: uno. Con mas, y la CPU acotada o
# repartida (un contenedor con limite de CPU, varios workers a la vez), los hilos
# se estorban entre si: una pagina trivial paso de 1,6 s a mas de 120 s, el plazo
# de arriba. OMP_THREAD_LIMIT en el entorno lo cambia.
TESSERACT_THREADS_ENV = "OMP_THREAD_LIMIT"
DEFAULT_TESSERACT_THREADS = "1"


def extract_text(
    filename: str,
    content: bytes,
    *,
    min_pdf_text_chars: int = 50,
    ocr_language: str = "spa",
    max_ocr_pages: int = 10,
    max_pdf_pages: int = 50,
) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".txt":
        return content.decode("utf-8", errors="replace")
    if ext == ".pdf":
        text = _pdf_text(content, max_pdf_pages)
        if len(text.strip()) >= min_pdf_text_chars:
            return text
        return _ocr_pdf(content, ocr_language, max_ocr_pages)
    if ext in IMAGE_EXTENSIONS:
        return _ocr_image(content, ocr_language, max_ocr_pages)
    raise UnsupportedFormatError(
        f"Formato no soportado: {ext or filename}. Soportados: {sorted(SUPPORTED_EXTENSIONS)}"
    )


def _pdf_text(content: bytes, max_pages: int = 50) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    pages = islice(reader.pages, max(1, max_pages))
    return "\n\n".join(page.extract_text() or "" for page in pages)


def _page_pixels(width_pt: float, height_pt: float, dpi: int) -> float:
    return (abs(width_pt) / 72 * dpi) * (abs(height_pt) / 72 * dpi)


def ocr_dpi(width_pt: float, height_pt: float) -> int:
    """Resolucion a la que rasterizar una pagina sin pasar de MAX_OCR_PAGE_PIXELS."""
    pixels = _page_pixels(width_pt, height_pt, OCR_DPI)
    if pixels <= MAX_OCR_PAGE_PIXELS:
        return OCR_DPI
    return max(1, math.floor(OCR_DPI * math.sqrt(MAX_OCR_PAGE_PIXELS / pixels)))


def _poppler_page_size(info: dict, number: int) -> tuple[float, float]:
    """Ancho y alto en puntos de una pagina, de la salida de pdfinfo.

    Con rango de paginas pdfinfo escribe una linea por pagina,
    "Page    2 size:  14400 x 14400 pts", que pdf2image deja como clave y valor.
    """
    for key, value in info.items():
        if key.split() == ["Page", str(number), "size"]:
            parts = str(value).split()
            if len(parts) >= 3 and parts[1] == "x":
                return float(parts[0]), float(parts[2])
    raise ValueError(f"pdfinfo no da el tamano de la pagina {number}")


def _tesseract(image, language: str) -> str:
    """Texto de una imagen con tesseract, con sus hilos y su plazo acotados."""
    import pytesseract  # requiere tesseract-ocr + tesseract-ocr-spa

    # pytesseract lanza tesseract con el entorno de este proceso (api o worker): el
    # limite de hilos se deja ahi, salvo que el entorno ya traiga uno. Uno vacio
    # cuenta como no definido: OpenMP lo ignoraria y volveria a todos los nucleos.
    if not os.environ.get(TESSERACT_THREADS_ENV):
        os.environ[TESSERACT_THREADS_ENV] = DEFAULT_TESSERACT_THREADS
    try:
        return pytesseract.image_to_string(
            image, lang=language, timeout=OCR_SUBPROCESS_TIMEOUT_SECONDS
        )
    except RuntimeError as exc:
        # pytesseract mata el proceso al agotar el plazo, pero lo cuenta con un
        # RuntimeError generico ("Tesseract process timeout") que public_error no
        # distingue de un fallo cualquiera: el documento salia con «Error interno».
        # Un tesseract que termina con error es TesseractError, una subclase.
        if type(exc) is RuntimeError and "timeout" in str(exc).lower():
            raise TesseractTimeoutError(
                f"tesseract no termino en {OCR_SUBPROCESS_TIMEOUT_SECONDS} s"
            ) from exc
        raise


def _rasterize_page(pdf_path: str, number: int, dpi: int):
    """Una pagina del PDF como imagen en grises; None si pdftoppm no escribe nada.

    pdftoppm se llama directamente, con plazo. convert_from_bytes de pdf2image
    ejecutaba antes, por su cuenta y sin plazo, un `pdfinfo` y un `pdftoppm -v`: si
    un PDF los dejaba colgados, el limite blando de Celery interrumpia Python y el
    proceso seguia vivo. `-cropbox`: el mismo recuadro que mide pdfinfo.
    """
    from PIL import Image

    command = ["pdftoppm", "-r", str(dpi), "-gray", "-cropbox"]
    command += ["-f", str(number), "-l", str(number), pdf_path]
    try:
        # Sin fichero de salida pdftoppm escribe el PGM en su salida estandar; al
        # agotar el plazo, subprocess.run mata el proceso antes de lanzar la excepcion.
        result = subprocess.run(
            command, capture_output=True, timeout=OCR_SUBPROCESS_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        from pdf2image.exceptions import PDFPopplerTimeoutError

        raise PDFPopplerTimeoutError("Run poppler timeout.") from exc
    if not result.stdout:
        return None
    return Image.open(io.BytesIO(result.stdout))


def _ocr_pdf(content: bytes, language: str, max_pages: int) -> str:
    from pdf2image import pdfinfo_from_path  # requiere poppler-utils
    from PIL import Image

    last_page = max(1, max_pages)
    texts: list[str] = []
    # Un unico temporal para pdfinfo y para el pdftoppm de cada pagina.
    with tempfile.TemporaryDirectory() as tmp:
        pdf_path = os.path.join(tmp, "documento.pdf")
        Path(pdf_path).write_bytes(content)
        # El tamano de cada pagina se le pregunta a poppler (pdfinfo), que es quien la
        # rasteriza, y no a pypdf: no leen igual un PDF con claves repetidas, y la
        # pagina que para pypdf era una A4 podia ser para pdftoppm de 150 x 150
        # pulgadas (2.025 Mpx a 300 dpi y 3,9 GB de pico con un PDF de 357 bytes).
        # pdfinfo da el CropBox, asi que se rasteriza ese mismo recuadro.
        info = pdfinfo_from_path(
            pdf_path, first_page=1, last_page=last_page, timeout=OCR_SUBPROCESS_TIMEOUT_SECONDS
        )
        # Pagina a pagina y en escala de grises (Tesseract binariza igualmente): en
        # memoria solo hay una pagina, no las max_pages en RGB a la vez.
        for number in range(1, min(last_page, info["Pages"]) + 1):
            width_pt, height_pt = _poppler_page_size(info, number)
            dpi = ocr_dpi(width_pt, height_pt)
            if not _page_pixels(width_pt, height_pt, dpi) <= MAX_OCR_PAGE_PIXELS:
                # Ni a 1 dpi cabe (mas de 160 m de lado): se rechaza en vez de rasterizarla.
                raise Image.DecompressionBombError(
                    f"Pagina {number} de {width_pt:g} x {height_pt:g} puntos: demasiado grande"
                )
            image = _rasterize_page(pdf_path, number, dpi)
            if image is not None:
                texts.append(_tesseract(image, language))
    return "\n\n".join(texts)


def _ocr_image(content: bytes, language: str, max_pages: int = 10) -> str:
    from PIL import Image, ImageOps, UnidentifiedImageError

    image = Image.open(io.BytesIO(content), formats=IMAGE_FORMATS)
    # Un TIFF de escaner trae una pagina por fotograma. Leyendo solo el primero, el
    # resto de la factura (los totales suelen ir en la ultima hoja) se perdia sin
    # ningun aviso. Solo en TIFF (un JPEG de movil puede traer una miniatura como
    # segundo fotograma) y con el mismo tope de paginas que los PDF escaneados.
    last_page = max(1, max_pages) if image.format == "TIFF" else 1
    texts: list[str] = []
    for number in range(last_page):
        try:
            # De una en una y sin `n_frames`, que recorre el fichero entero para
            # contarlas: un TIFF de pocos MB puede declarar decenas de miles.
            image.seek(number)
        except EOFError:
            break  # no hay mas paginas
        except Exception as exc:  # noqa: BLE001 - Pillow falla de varias formas
            # Un TIFF cortado a media subida: la pagina siguiente no se puede leer.
            raise UnidentifiedImageError("TIFF truncado o danado") from exc
        # Pillow solo avisa entre MAX_IMAGE_PIXELS y el doble (89 a 179 Mpx), y solo
        # mira la primera pagina: una imagen asi ocupa cientos de MB al decodificarla,
        # y otro tanto en tesseract.
        if image.width * image.height > (Image.MAX_IMAGE_PIXELS or math.inf):
            raise Image.DecompressionBombError(
                f"Imagen de {image.width}x{image.height} pixeles: demasiado grande"
            )
        # La foto de una factura hecha con el movil guarda los pixeles como los da el
        # sensor y la orientacion en la etiqueta EXIF: un visor la muestra derecha, pero
        # pytesseract la vuelve a guardar sin EXIF y tesseract (que no detecta el giro
        # por defecto) la leia tumbada. Se gira aqui, sobre la misma imagen.
        try:
            ImageOps.exif_transpose(image, in_place=True)
        except OSError as exc:
            # exif_transpose decodifica la imagen: una cortada a media subida falla
            # aqui, y como OSError salia con «Error interno procesando el documento».
            raise UnidentifiedImageError("Imagen truncada o danada") from exc
        texts.append(_tesseract(image, language))
    return "\n\n".join(texts)
