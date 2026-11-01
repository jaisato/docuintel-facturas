"""Extraccion de texto por formato, con OCR como respaldo para escaneados.

Estrategia:
  1. `.txt`             -> decodificacion directa (util para demos y tests).
  2. `.pdf` con texto   -> pypdf (rapido, sin OCR).
  3. `.pdf` escaneado   -> pdf2image + Tesseract (lazy import; requiere binarios).
  4. `.png/.jpg/.tiff`  -> Tesseract.
"""

from __future__ import annotations

import io
from pathlib import Path


class UnsupportedFormatError(ValueError):
    pass


SUPPORTED_EXTENSIONS = {".txt", ".pdf", ".png", ".jpg", ".jpeg", ".tiff"}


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
    from itertools import islice

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    pages = islice(reader.pages, max(1, max_pages))
    return "\n\n".join(page.extract_text() or "" for page in pages)


def _ocr_pdf(content: bytes, language: str, max_pages: int) -> str:
    import pytesseract  # requiere tesseract-ocr + tesseract-ocr-spa
    from pdf2image import convert_from_bytes  # requiere poppler-utils

    pages = convert_from_bytes(content, dpi=300, first_page=1, last_page=max_pages)
    return "\n\n".join(pytesseract.image_to_string(p, lang=language) for p in pages)


def _ocr_image(content: bytes, language: str) -> str:
    import pytesseract
    from PIL import Image

    image = Image.open(io.BytesIO(content))
    return pytesseract.image_to_string(image, lang=language)
