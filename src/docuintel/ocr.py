"""Extraccion de texto por formato, con OCR como respaldo para escaneados.

Estrategia:
  1. `.txt`             -> decodificacion directa (util para demos y tests).
  2. `.pdf` con texto   -> pypdf (rapido, sin OCR).
  3. `.pdf` escaneado   -> pdf2image + Tesseract (lazy import; requiere binarios).
  4. `.png/.jpg/.tiff`  -> Tesseract.
"""

from __future__ import annotations

import io
import math
from itertools import islice
from pathlib import Path


class UnsupportedFormatError(ValueError):
    pass


SUPPORTED_EXTENSIONS = {".txt", ".pdf", ".png", ".jpg", ".jpeg", ".tiff"}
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
# pdftoppm y tesseract son subprocesos: con timeout, pdf2image y pytesseract los
# matan al agotarlo. El limite blando de Celery interrumpe Python, pero no al
# subproceso, que seguia consumiendo CPU despues de que la tarea terminara.
OCR_SUBPROCESS_TIMEOUT_SECONDS = 120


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
    if ext in {".png", ".jpg", ".jpeg", ".tiff"}:
        return _ocr_image(content, ocr_language)
    raise UnsupportedFormatError(
        f"Formato no soportado: {ext or filename}. Soportados: {sorted(SUPPORTED_EXTENSIONS)}"
    )


def _pdf_text(content: bytes, max_pages: int = 50) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    pages = islice(reader.pages, max(1, max_pages))
    return "\n\n".join(page.extract_text() or "" for page in pages)


def ocr_dpi(width_pt: float, height_pt: float) -> int:
    """Resolucion a la que rasterizar una pagina sin pasar de MAX_OCR_PAGE_PIXELS."""
    pixels = (abs(width_pt) / 72 * OCR_DPI) * (abs(height_pt) / 72 * OCR_DPI)
    if pixels <= MAX_OCR_PAGE_PIXELS:
        return OCR_DPI
    return max(1, math.floor(OCR_DPI * math.sqrt(MAX_OCR_PAGE_PIXELS / pixels)))


def _ocr_pdf(content: bytes, language: str, max_pages: int) -> str:
    import pytesseract  # requiere tesseract-ocr + tesseract-ocr-spa
    from pdf2image import convert_from_bytes  # requiere poppler-utils
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    texts: list[str] = []
    # Pagina a pagina y en escala de grises (Tesseract binariza igualmente): en
    # memoria solo hay una pagina, no las max_pages en RGB a la vez.
    for number, page in enumerate(islice(reader.pages, max(1, max_pages)), start=1):
        unit = float(page.user_unit or 1)
        dpi = ocr_dpi(float(page.mediabox.width) * unit, float(page.mediabox.height) * unit)
        images = convert_from_bytes(
            content,
            dpi=dpi,
            first_page=number,
            last_page=number,
            grayscale=True,
            timeout=OCR_SUBPROCESS_TIMEOUT_SECONDS,
        )
        texts.extend(
            pytesseract.image_to_string(
                image, lang=language, timeout=OCR_SUBPROCESS_TIMEOUT_SECONDS
            )
            for image in images
        )
    return "\n\n".join(texts)


def _ocr_image(content: bytes, language: str) -> str:
    import pytesseract
    from PIL import Image

    image = Image.open(io.BytesIO(content), formats=IMAGE_FORMATS)
    # Pillow solo avisa entre MAX_IMAGE_PIXELS y el doble (89 a 179 Mpx): una
    # imagen asi ocupa cientos de MB al decodificarla, y otro tanto en tesseract.
    if image.width * image.height > (Image.MAX_IMAGE_PIXELS or math.inf):
        raise Image.DecompressionBombError(
            f"Imagen de {image.width}x{image.height} pixeles: demasiado grande"
        )
    return pytesseract.image_to_string(
        image, lang=language, timeout=OCR_SUBPROCESS_TIMEOUT_SECONDS
    )
