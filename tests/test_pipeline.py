import pytest

from docuintel.ocr import UnsupportedFormatError
from docuintel.pipeline import process_document


def test_factura_valida_alta_confianza(sample_invoice_text):
    result = process_document("factura.txt", sample_invoice_text.encode("utf-8"))
    assert result["fields"]["total_amount"] == 6050.0
    assert result["validation"]["emitter_tax_id_valid"] is True
    assert result["validation"]["iban_valid"] is True
    assert result["validation"]["amounts_consistent"] is True
    assert result["confidence"] >= 0.8
    assert result["needs_review"] is False


def test_factura_con_el_iban_de_otro_pais(sample_invoice_text):
    """Un IBAN aleman tiene 22 caracteres: salia cortado a 20 y como no valido."""
    espanol, aleman = "ES91 2100 0418 4502 0005 1332", "DE89 3704 0044 0532 0130 00"
    assert espanol in sample_invoice_text
    factura = sample_invoice_text.replace(espanol, aleman)
    result = process_document("factura.txt", factura.encode("utf-8"))
    assert result["fields"]["iban"] == "DE89370400440532013000"
    assert result["validation"]["iban_valid"] is True


def test_factura_de_la_luz_con_el_cups_encima_del_iban(sample_invoice_text):
    """El CUPS empieza por ES y tiene 20 caracteres: salia en lugar del IBAN, como no valido."""
    linea = "IBAN: ES91 2100 0418 4502 0005 1332"
    assert linea in sample_invoice_text
    factura = sample_invoice_text.replace(linea, f"CUPS: ES0021000000123456AB\n{linea}")
    result = process_document("factura.txt", factura.encode("utf-8"))
    assert result["fields"]["iban"] == "ES9121000418450200051332"
    assert result["validation"]["iban_valid"] is True


def test_importes_incoherentes_bajan_confianza(sample_invoice_text):
    manipulada = sample_invoice_text.replace("TOTAL FACTURA: 6.050,00", "TOTAL FACTURA: 9.999,00")
    result = process_document("factura.txt", manipulada.encode("utf-8"))
    assert result["validation"]["amounts_consistent"] is False
    assert result["needs_review"] is True


LINEA_DEL_IBAN = "IBAN: ES91 2100 0418 4502 0005 1332"


def _factura_con(sample_invoice_text: str, linea: str) -> bytes:
    """La factura de ejemplo con otra cosa en el sitio de su linea de IBAN."""
    assert LINEA_DEL_IBAN in sample_invoice_text
    return sample_invoice_text.replace(LINEA_DEL_IBAN, linea).encode("utf-8")


@pytest.mark.parametrize(
    ("linea", "iban"),
    [
        ("IBAN: ES91 2100 0418 4502 0005 1333", "ES9121000418450200051333"),
        ("IBAN: ES9121000418450200051333", "ES9121000418450200051333"),
        ("IBAN: DE89 3704 0044 0532 0130 01", "DE89370400440532013001"),
    ],
)
def test_un_iban_que_no_valida_manda_la_factura_a_revision(sample_invoice_text, linea, iban):
    """Con el resto correcto la confianza se queda en 0,9, por encima del umbral: la
    factura pasaba sin revision con una cuenta a la que no se puede pagar."""
    result = process_document("factura.txt", _factura_con(sample_invoice_text, linea))
    assert result["fields"]["iban"] == iban
    assert result["validation"]["iban_valid"] is False
    assert result["validation"]["amounts_consistent"] is True
    assert result["confidence"] == 0.9
    assert result["needs_review"] is True
    assert result["validation"]["iban_errors"] == [
        f"El IBAN {iban} no supera su control (modulo 97): puede llevar una errata"
    ]


def test_un_iban_valido_o_ausente_no_cambia_nada(sample_invoice_text):
    valido = process_document("factura.txt", sample_invoice_text.encode("utf-8"))
    ausente = process_document("factura.txt", _factura_con(sample_invoice_text, "Pago en efectivo"))
    assert valido["validation"]["iban_valid"] is True
    assert ausente["fields"]["iban"] is None
    assert "iban_valid" not in ausente["validation"]
    for result in (valido, ausente):
        assert result["confidence"] == 1.0
        assert result["needs_review"] is False
        assert "iban_errors" not in result["validation"]


@pytest.mark.parametrize(
    "linea",
    [
        "CUPS: ES0021000000123456AB",
        "CUPS: ES0021000000123456AB\nIBAN: ES91 **** **** **** **** 1332",
        "Ref. pedido: AB12 3456 7890 1234 5678",
    ],
)
def test_un_codigo_que_no_es_un_iban_no_manda_la_factura_a_revision(sample_invoice_text, linea):
    """Una factura sin IBAN, o con el IBAN enmascarado, trae otros codigos que se le
    parecen, y el primero sale en `iban` como no valido. No es un IBAN con una errata:
    si contara, una factura de la luz, que lleva siempre su CUPS, iria siempre a
    revision. Sigue como estaba: marcado como no valido y con la confianza en 0,9."""
    result = process_document("factura.txt", _factura_con(sample_invoice_text, linea))
    assert result["validation"]["iban_valid"] is False
    assert result["confidence"] == 0.9
    assert result["needs_review"] is False
    assert "iban_errors" not in result["validation"]


@pytest.mark.parametrize(
    ("quitar", "falta"),
    [
        (["FACTURA Nº: 2026-0147"], "invoice_number"),
        # Sin la fecha de emision saldria el vencimiento: se quitan las dos
        (["Fecha de emision: 15/06/2026", "Vencimiento: 15 de julio de 2026"], "issue_date"),
        # Sin el CIF del emisor el NIF del cliente pasaria a ser el del emisor
        (["CIF: A58818501", "NIF Cliente: B65410011"], "emitter_tax_id"),
    ],
)
def test_sin_numero_fecha_o_nif_del_emisor_va_a_revision(sample_invoice_text, quitar, falta):
    """Con un solo campo ausente la confianza se quedaba en 0,88, por encima del umbral:
    la factura pasaba sin revision y sin un dato sin el que no se puede registrar."""
    factura = sample_invoice_text
    for linea in quitar:
        assert linea in factura
        factura = factura.replace(linea, "")
    result = process_document("factura.txt", factura.encode("utf-8"))
    assert result["fields"][falta] is None
    assert result["confidence"] == 0.88
    assert result["needs_review"] is True
    assert result["validation"]["missing_fields"] == [falta]


def test_un_nif_del_emisor_que_no_valida_manda_la_factura_a_revision(sample_invoice_text):
    factura = sample_invoice_text.replace("CIF: A58818501", "CIF: A58818502")
    result = process_document("factura.txt", factura.encode("utf-8"))
    assert result["validation"]["emitter_tax_id_valid"] is False
    assert result["confidence"] == 0.9
    assert result["needs_review"] is True
    assert result["validation"]["tax_id_errors"] == [
        "El NIF del emisor A58818502 no supera su control: puede llevar una errata"
    ]


def test_el_nif_del_cliente_que_no_valida_no_la_fuerza(sample_invoice_text):
    """El cliente es quien recibe la factura: su NIF lo conoce sin leerlo de ella."""
    factura = sample_invoice_text.replace("B65410011", "B65410012")
    result = process_document("factura.txt", factura.encode("utf-8"))
    assert result["validation"]["customer_tax_id_valid"] is False
    assert result["needs_review"] is False
    assert "tax_id_errors" not in result["validation"]
    assert "missing_fields" not in result["validation"]


def test_documento_pobre_necesita_revision():
    result = process_document("nota.txt", b"Nota interna sin datos fiscales relevantes")
    assert result["confidence"] < 0.5
    assert result["needs_review"] is True


def test_formato_no_soportado():
    with pytest.raises(UnsupportedFormatError):
        process_document("datos.xlsx", b"contenido")


def _pdf_en_blanco(*tamanos):
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    for ancho, alto in tamanos:
        writer.add_blank_page(width=ancho, height=alto)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _pdf_con_texto(texto: str, algoritmo: str | None = None, contrasena: str = "") -> bytes:
    """Un PDF de una pagina con `texto` en Helvetica, una linea por renglon.

    Con `algoritmo` sale cifrado como los que generan muchos programas de facturacion:
    sin contrasena de apertura (`contrasena` vacia), solo con la de propietario, que
    impide editarlo; cualquier visor lo abre sin pedir nada.
    """
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    pagina = writer.add_blank_page(width=595, height=842)
    fuente = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    pagina[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): fuente})}
    )
    renglones = []
    for linea in texto.splitlines():
        escapada = linea.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        renglones.append(f"({escapada}) Tj 0 -14 Td")
    contenido = DecodedStreamObject()
    contenido.set_data(f"BT /F1 11 Tf 72 790 Td {' '.join(renglones)} ET".encode("latin-1"))
    pagina.replace_contents(contenido)
    if algoritmo:
        writer.encrypt(
            user_password=contrasena, owner_password="propietario", algorithm=algoritmo
        )
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


FACTURA_EN_PDF = """ACME CONSULTORIA TECNOLOGICA S.A.
CIF: A58818501
FACTURA No: 2026-0147
Fecha de emision: 15/06/2026
NIF Cliente: B65410011
Base imponible: 5.000,00 EUR
IVA (21%): 1.050,00 EUR
TOTAL FACTURA: 6.050,00 EUR
IBAN: ES91 2100 0418 4502 0005 1332"""


@pytest.mark.parametrize("algoritmo", [None, "RC4-128", "AES-128", "AES-256"])
def test_un_pdf_cifrado_sin_contrasena_de_apertura_se_lee(algoritmo):
    """Los cifrados con AES salian con «Error interno procesando el documento»: pypdf
    necesita cryptography para descifrarlos (DependencyError) y no estaba instalada.
    Solo los RC4, mas antiguos, se leian."""
    result = process_document("factura.pdf", _pdf_con_texto(FACTURA_EN_PDF, algoritmo))
    assert result["fields"]["invoice_number"] == "2026-0147"
    assert result["fields"]["total_amount"] == 6050.0
    assert result["fields"]["iban"] == "ES9121000418450200051332"
    assert result["needs_review"] is False


@pytest.mark.parametrize("algoritmo", ["RC4-128", "AES-256"])
def test_un_pdf_con_contrasena_de_apertura_dice_que_esta_cifrado(algoritmo):
    from docuintel.processing import public_error

    pdf = _pdf_con_texto(FACTURA_EN_PDF, algoritmo, contrasena="secreta")
    with pytest.raises(Exception) as info:
        process_document("factura.pdf", pdf)
    assert public_error(info.value) == "PDF cifrado: no se puede extraer el texto"


def test_un_pdf_que_pypdf_corta_por_sus_limites_no_es_un_error_interno():
    """pypdf corta con LimitReachedError, que no hereda de PdfReadError, un PDF roto u
    hostil (aqui, una tabla xref que declara 100000 entradas en un fichero de 400 bytes):
    salia «Error interno procesando el documento», como un fallo del servidor."""
    from docuintel.processing import public_error

    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] >>",
    ]
    pdf = b"%PDF-1.4\n"
    offsets = []
    for numero, cuerpo in enumerate(objetos, start=1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (numero, cuerpo)
    xref = len(pdf)
    pdf += b"xref\n0 100000\n0000000000 65535 f \n"
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    pdf += b"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref

    with pytest.raises(Exception) as info:
        process_document("factura.pdf", pdf)
    assert type(info.value).__name__ == "LimitReachedError"
    assert public_error(info.value) == "PDF ilegible o danado"


def _ocr_simulado(monkeypatch, tamanos=None, consultas=None):
    """pdfinfo, pdftoppm y pytesseract de mentira: registran cada llamada.

    pdfinfo responde con `tamanos` (ancho y alto en puntos de cada pagina) o, si
    no se dan, con los que pypdf lee del PDF. De pdftoppm se anotan las opciones
    con las que se le llama y el plazo.
    """
    import sys
    import types

    from docuintel import ocr

    rasterizadas: list[dict] = []
    reconocidas: list[dict] = []

    def run(command, **kwargs):
        assert command[0] == "pdftoppm"
        opcion = {nombre: command[command.index(nombre) + 1] for nombre in ("-r", "-f", "-l")}
        rasterizadas.append(
            {
                "dpi": int(opcion["-r"]),
                "first_page": int(opcion["-f"]),
                "last_page": int(opcion["-l"]),
                "grayscale": "-gray" in command,
                "use_cropbox": "-cropbox" in command,
                "timeout": kwargs.get("timeout"),
            }
        )
        # Un PGM de 1 x 1 cuyo unico pixel es el numero de pagina
        pgm = b"P5\n1 1\n255\n" + bytes([int(opcion["-f"])])
        return types.SimpleNamespace(stdout=pgm, stderr=b"", returncode=0)

    def image_to_string(imagen, **kwargs):
        reconocidas.append(kwargs)
        return f"texto de pagina-{imagen.getpixel((0, 0))}"

    def pdfinfo_from_path(pdf_path, **kwargs):
        if consultas is not None:
            consultas.append(kwargs)
        paginas = tamanos
        if paginas is None:
            from pypdf import PdfReader

            paginas = [
                (float(p.mediabox.width), float(p.mediabox.height))
                for p in PdfReader(pdf_path).pages
            ]
        # Como `pdfinfo -f 1 -l N`: "Page    2 size:  14400 x 14400 pts"
        info = {"Pages": len(paginas)}
        for numero, (ancho, alto) in enumerate(paginas[: kwargs["last_page"]], start=1):
            info[f"Page {numero:4d} size"] = f"{ancho:g} x {alto:g} pts"
        return info

    monkeypatch.setitem(
        sys.modules, "pdf2image", types.SimpleNamespace(pdfinfo_from_path=pdfinfo_from_path)
    )
    monkeypatch.setitem(
        sys.modules, "pytesseract", types.SimpleNamespace(image_to_string=image_to_string)
    )
    monkeypatch.setattr("docuintel.ocr.subprocess.run", run)
    monkeypatch.setattr(ocr, "_pdf_text", lambda content, *a: "")  # PDF escaneado, sin texto
    return rasterizadas, reconocidas


def test_ocr_de_pdf_limita_las_paginas_rasterizadas(monkeypatch):
    from docuintel import ocr

    rasterizadas, reconocidas = _ocr_simulado(monkeypatch)
    a4 = (595, 842)
    texto = ocr.extract_text("escaneada.pdf", _pdf_en_blanco(*[a4] * 5), max_ocr_pages=3)
    assert texto == "texto de pagina-1\n\ntexto de pagina-2\n\ntexto de pagina-3"
    # Una pagina por llamada (solo una en memoria), en grises y con timeout
    assert [(r["first_page"], r["last_page"]) for r in rasterizadas] == [(1, 1), (2, 2), (3, 3)]
    assert all(r["dpi"] == 300 and r["grayscale"] for r in rasterizadas)
    assert all(r["timeout"] > 0 for r in rasterizadas)
    assert all(r["timeout"] > 0 and r["lang"] == "spa" for r in reconocidas)


def test_una_pagina_enorme_se_rasteriza_a_menos_dpi(monkeypatch):
    from docuintel import ocr

    rasterizadas, _ = _ocr_simulado(monkeypatch)
    # 200 x 200 pulgadas (el maximo del formato PDF): 3.600 Mpx a 300 dpi
    ocr.extract_text("plano.pdf", _pdf_en_blanco((595, 842), (14400, 14400)), max_ocr_pages=5)
    assert rasterizadas[0]["dpi"] == 300
    dpi = rasterizadas[1]["dpi"]
    assert dpi < 300
    assert (200 * dpi) ** 2 <= ocr.MAX_OCR_PAGE_PIXELS
    assert ocr.ocr_dpi(595, 842) == 300


def test_el_tamano_de_la_pagina_lo_da_poppler_no_pypdf(monkeypatch):
    """pypdf y poppler no leen igual un PDF con claves repetidas: la pagina que
    pypdf ve como una A4 puede ser, para quien la rasteriza, de 150 x 150
    pulgadas (2.025 Mpx a 300 dpi con un PDF de 357 bytes)."""
    from docuintel import ocr

    consultas: list[dict] = []
    rasterizadas, _ = _ocr_simulado(monkeypatch, tamanos=[(10800, 10800)], consultas=consultas)
    ocr.extract_text("trampa.pdf", _pdf_en_blanco((595, 842)), max_ocr_pages=5)
    assert (150 * rasterizadas[0]["dpi"]) ** 2 <= ocr.MAX_OCR_PAGE_PIXELS
    # pdfinfo da el CropBox: se rasteriza ese mismo recuadro. Y corre con timeout
    assert rasterizadas[0]["use_cropbox"] is True
    assert consultas[0]["timeout"] > 0
    assert (consultas[0]["first_page"], consultas[0]["last_page"]) == (1, 5)


def test_una_pagina_que_no_cabe_ni_a_1_dpi_se_rechaza(monkeypatch):
    from PIL import Image

    from docuintel import ocr
    from docuintel.processing import public_error

    # 2.000.000 pt de lado (700 m): a 1 dpi siguen siendo 771 Mpx
    tamanos = [(595, 842), (2_000_000, 2_000_000)]
    rasterizadas, _ = _ocr_simulado(monkeypatch, tamanos=tamanos)
    with pytest.raises(Image.DecompressionBombError) as info:
        ocr.extract_text("plano.pdf", _pdf_en_blanco((595, 842), (595, 842)), max_ocr_pages=5)
    assert [r["first_page"] for r in rasterizadas] == [1]
    assert public_error(info.value) == "Imagen demasiado grande"


def test_el_tamano_se_lee_de_la_salida_de_pdfinfo():
    from docuintel import ocr

    # Tal cual la devuelve pdf2image.pdfinfo_from_bytes con poppler 25.03
    info = {
        "Pages": 12,
        "Page    1 size": "595 x 842 pts (A4)",
        "Page    1 rot": "0",
        "Page    2 size": "14400 x 14400 pts",
        "Page    2 rot": "90",
        "Page   10 size": "1e+07 x 612.5 pts",
    }
    assert ocr._poppler_page_size(info, 1) == (595.0, 842.0)
    assert ocr._poppler_page_size(info, 2) == (14400.0, 14400.0)
    assert ocr._poppler_page_size(info, 10) == (1e7, 612.5)
    with pytest.raises(ValueError):
        ocr._poppler_page_size(info, 3)


def _imagen(formato, tamano=(8, 8)):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", tamano, color=255).save(buf, format=formato)
    return buf.getvalue()


def test_ocr_de_imagen_solo_acepta_los_formatos_soportados(monkeypatch):
    from PIL import UnidentifiedImageError

    from docuintel import ocr

    _, reconocidas = _ocr_simulado(monkeypatch)
    assert ocr.extract_text("escaneo.png", _imagen("PNG")).startswith("texto de")
    # Un BMP (o un PSD, un EPS...) renombrado a .png no llega a decodificarse
    with pytest.raises(UnidentifiedImageError):
        ocr.extract_text("escaneo.png", _imagen("BMP"))
    assert len(reconocidas) == 1


@pytest.mark.parametrize("nombre", ["escaneo.tif", "ESCANEO.TIF", "escaneo.tiff"])
def test_ocr_de_imagen_acepta_el_tiff_con_las_dos_extensiones(monkeypatch, nombre):
    """«.tif» es como guardan el TIFF la mayoria de escaneres: antes daba un 415."""
    from docuintel import ocr

    _, reconocidas = _ocr_simulado(monkeypatch)
    assert ocr.extract_text(nombre, _imagen("TIFF")).startswith("texto de")
    assert len(reconocidas) == 1


def _tiff_de_varias_paginas(paginas, tamano=(8, 8)):
    """Un TIFF como el de un escaner: una pagina por fotograma, de gris 1, 2, 3..."""
    import io

    from PIL import Image

    hojas = [Image.new("L", tamano, color=numero) for numero in range(1, paginas + 1)]
    buf = io.BytesIO()
    hojas[0].save(buf, format="TIFF", save_all=True, append_images=hojas[1:])
    return buf.getvalue()


def test_ocr_de_un_tiff_de_varias_paginas_las_lee_todas(monkeypatch):
    """Solo se leia la primera hoja: el resto de la factura se perdia sin aviso."""
    from docuintel import ocr

    _, reconocidas = _ocr_simulado(monkeypatch)
    texto = ocr.extract_text("escaneo.tif", _tiff_de_varias_paginas(3))
    assert texto == "texto de pagina-1\n\ntexto de pagina-2\n\ntexto de pagina-3"
    assert len(reconocidas) == 3


def test_ocr_de_un_tiff_respeta_el_tope_de_paginas(monkeypatch):
    """El mismo MAX_OCR_PAGES que acota los PDF escaneados."""
    from docuintel import ocr

    _, reconocidas = _ocr_simulado(monkeypatch)
    texto = ocr.extract_text("escaneo.tif", _tiff_de_varias_paginas(5), max_ocr_pages=2)
    assert texto == "texto de pagina-1\n\ntexto de pagina-2"
    assert len(reconocidas) == 2


def test_ocr_de_un_tiff_rechaza_una_pagina_posterior_demasiado_grande(monkeypatch):
    """Pillow solo comprueba el tamano de la primera pagina al abrir el fichero."""
    import io

    from PIL import Image

    from docuintel import ocr

    _, reconocidas = _ocr_simulado(monkeypatch)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    buf = io.BytesIO()
    Image.new("L", (8, 8), color=1).save(
        buf, format="TIFF", save_all=True, append_images=[Image.new("L", (20, 20), color=2)]
    )
    with pytest.raises(Image.DecompressionBombError):
        ocr.extract_text("escaneo.tif", buf.getvalue())
    assert len(reconocidas) == 1


@pytest.mark.parametrize("paginas", [1, 3])
def test_ocr_de_un_tiff_cortado_es_una_imagen_ilegible(monkeypatch, paginas):
    """Un TIFF cortado a media subida: error claro, no «Error interno»."""
    from PIL import UnidentifiedImageError

    from docuintel import ocr
    from docuintel.processing import public_error

    _ocr_simulado(monkeypatch)
    entero = _tiff_de_varias_paginas(paginas, tamano=(64, 64))
    with pytest.raises(UnidentifiedImageError) as error:
        ocr.extract_text("escaneo.tif", entero[: len(entero) // 2])
    assert public_error(error.value) == "Imagen ilegible o en un formato no reconocido"


def test_ocr_de_imagen_rechaza_las_que_pillow_solo_avisa(monkeypatch):
    from PIL import Image

    from docuintel import ocr
    from docuintel.processing import public_error

    _ocr_simulado(monkeypatch)
    # Entre MAX_IMAGE_PIXELS y el doble, Pillow solo emite un aviso
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.warns(Image.DecompressionBombWarning), pytest.raises(
        Image.DecompressionBombError
    ) as info:
        ocr.extract_text("grande.jpg", _imagen("JPEG", (12, 12)))
    assert public_error(info.value) == "Imagen demasiado grande"


def _foto(formato, orientacion=None):
    """Una «foto» de 40 x 20 pixeles con un punto negro arriba a la izquierda y, si se
    da, la orientacion EXIF con la que la guarda la camara de un movil."""
    import io

    from PIL import Image

    imagen = Image.new("L", (40, 20), color=255)
    imagen.putpixel((0, 0), 0)
    exif = Image.Exif()
    if orientacion:
        exif[0x0112] = orientacion
    buf = io.BytesIO()
    imagen.save(buf, format=formato, exif=exif)
    return buf.getvalue()


def _tesseract_que_mira(monkeypatch) -> list:
    """Sustituye pytesseract por uno que guarda una copia de cada imagen que recibe."""
    import sys
    import types

    vistas = []

    def image_to_string(imagen, **kwargs):
        vistas.append(imagen.copy())
        return ""

    monkeypatch.setitem(
        sys.modules, "pytesseract", types.SimpleNamespace(image_to_string=image_to_string)
    )
    return vistas


@pytest.mark.parametrize(
    ("orientacion", "tamano", "punto"),
    # 6: tomada en vertical, se ve derecha girandola 90 grados a la derecha; 8, a la
    # izquierda; 3, boca abajo. 1 o sin etiqueta: tal cual.
    [(6, (20, 40), (19, 0)), (8, (20, 40), (0, 39)), (3, (40, 20), (39, 19)),
     (1, (40, 20), (0, 0)), (None, (40, 20), (0, 0))],
)
@pytest.mark.parametrize("formato", ["JPEG", "PNG", "TIFF"])
def test_la_foto_de_una_factura_llega_derecha_a_tesseract(
    monkeypatch, formato, orientacion, tamano, punto
):
    """pytesseract vuelve a guardar la imagen sin su EXIF: la foto de un movil (pixeles
    del sensor y orientacion en la etiqueta) le llegaba tumbada a tesseract."""
    from docuintel import ocr

    vistas = _tesseract_que_mira(monkeypatch)
    ocr.extract_text(f"foto.{formato.lower()}", _foto(formato, orientacion))
    assert len(vistas) == 1
    assert vistas[0].size == tamano
    # El punto negro donde se ve en un visor (el JPEG mueve un poco los valores)
    assert vistas[0].getpixel(punto) < 128


def test_extraccion_de_texto_de_pdf_limita_las_paginas(monkeypatch):
    import io

    from pypdf import PageObject, PdfWriter

    from docuintel import ocr

    writer = PdfWriter()
    for _ in range(30):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)

    leidas = []
    monkeypatch.setattr(PageObject, "extract_text", lambda self, *a, **k: leidas.append(1) or "")
    ocr._pdf_text(buf.getvalue(), 5)
    assert len(leidas) == 5


def test_errores_internos_no_llegan_al_cliente():
    from docuintel.ocr import UnsupportedFormatError
    from docuintel.processing import public_error

    assert public_error(OSError("[Errno 2] /data/uploads/abc.pdf")) == (
        "Error interno procesando el documento"
    )
    assert public_error(UnsupportedFormatError("Formato no soportado: .doc")) == (
        "Formato no soportado: .doc"
    )

    class PdfReadError(Exception):  # mismo nombre que la de pypdf
        pass

    class Hija(PdfReadError):
        pass

    assert public_error(Hija("xref en /tmp/x")) == "PDF ilegible o danado"
