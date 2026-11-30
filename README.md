# 📄 DocuIntel Facturas — Document Intelligence (IDP)

Servicio de **procesamiento inteligente de documentos** que recibe facturas (PDF nativo, PDF escaneado, imagen o texto), extrae automáticamente los campos clave, **valida los identificadores fiscales españoles** (NIF/NIE/CIF con dígito de control, IBAN con módulo 97) y la **coherencia aritmética** de los importes, y asigna una **puntuación de confianza** que decide si la factura pasa directa o necesita revisión humana (*human-in-the-loop*).

> **Por qué este proyecto**: la automatización documental (cuentas a pagar, siniestros, contratación) es uno de los casos de uso de IA más contratados por banca, seguros y consultoras en España, y las ofertas de *NLP/AI Engineer* piden exactamente esta combinación: OCR + extracción + validación de negocio + arquitectura asíncrona con colas.

---

## ✨ Qué hace

1. **Ingesta vía API** (`POST /documents`): el fichero se persiste y el procesado se **encola en Celery** (respuesta inmediata `202 Accepted`).
2. **Extracción de texto por formato**: PDF nativo → `pypdf` (también el protegido solo con contraseña de propietario, cifrado con RC4 o AES, que cualquier visor abre sin pedirla; uno con contraseña de apertura sale como «PDF cifrado»); PDF escaneado o imagen → **Tesseract OCR** (modelo español; la foto hecha con el móvil se endereza antes según su orientación EXIF); `.txt` directo (útil para demos).
3. **Parsing de campos** con reglas robustas a formatos españoles: nº de factura (sin confundirlo con la fecha o el total de la factura), fecha de emisión (la que va tras su etiqueta, «Fecha de emisión», «Fecha factura»..., y no la primera del texto, que puede ser el vencimiento o el periodo de facturación; incluye "15 de julio de 2026" y `2026-07-15`; una fecha que no existe, como el 31/02, se salta), NIF/CIF de emisor y cliente (seguidos o con guion, `B-65410011`; con guion solo si validan), base imponible, tipo y cuota de IVA, total e IBAN (el de cualquier país del registro de IBAN, impreso seguido o en grupos de cuatro; un código más corto impreso encima, como el CUPS de una factura de la luz, se salta; un IBAN de cuerpo entero que no valida sale tal cual, marcado como no válido, y no se cambia por otro que valide más abajo). Importes en formato `1.234,56 €`, `1,234.56` o, sin decimales, `6.050 €` (un separador seguido de tres dígitos es el de miles).
4. **Validación de negocio**: dígito de control de NIF/NIE/CIF, checksum IBAN (mod-97) y longitud del IBAN de su país, y `base + IVA = total` con tolerancia de céntimos.
5. **Confianza y triaje**: score [0-1] combinando completitud (60 %) y validaciones (40 %); si `< 0.8` → `needs_review`. Con cualquier puntuación van también a revisión la factura con importes incoherentes, la que trae un IBAN que no valida, la que no trae número, fecha o NIF del emisor (sin ellos no se puede registrar) y la de un NIF del emisor que no valida; el motivo queda en `validation` (`amount_errors`, `iban_errors`, `missing_fields`, `tax_id_errors`). Un NIF del cliente que no valida sale marcado, sin forzar la revisión: es el de quien recibe la factura. Un IBAN ausente no cambia nada, y tampoco un código que sale en `iban` sin ser un IBAN de cuerpo entero (el CUPS de una factura de la luz sin IBAN, un número de pedido): sigue marcado como no válido, sin forzar la revisión.
6. **Consulta de resultados**: `GET /documents/{id}` (estado + campos + validaciones), listados filtrables y `/stats`.

## 🏗️ Arquitectura

```
 cliente ──POST /documents──▶ API FastAPI ──┬─▶ PostgreSQL (estado + resultados JSON)
                 202 + id                   ├─▶ volumen /data/uploads (fichero)
                                            └─▶ Redis (cola Celery)
                                                     │
                                              worker Celery ──▶ pipeline:
                                                     │     extract_text (pypdf | Tesseract)
                                                     │     → InvoiceParser (regex ES)
                                                     │     → validadores fiscales
                                                     │     → confianza + needs_review
                                                     └──▶ actualiza PostgreSQL
 cliente ──GET /documents/{id}──▶ API ──▶ PostgreSQL
```

Piezas clave del código (`src/docuintel/`): `validators.py` (NIF/NIE/CIF/IBAN/importes), `extraction.py` (parser), `ocr.py` (estrategia de texto por formato), `pipeline.py` (orquestación pura y testeable), `processing.py` (modo síncrono o Celery), `tasks.py` (worker), `db.py` (SQLAlchemy 2.0), `api/main.py`.

**Decisión de diseño**: el pipeline es una **función pura** sin dependencia de Celery ni de la BD → los tests lo ejecutan inline (`DOCU_SYNC_PROCESSING=true`) y el worker de producción reutiliza el mismo código. SQLite en tests, PostgreSQL en Docker, sin cambiar una línea.

## 🚀 Arranque local con Docker

```bash
docker compose up --build -d
```

| Servicio | Descripción |
|---|---|
| `api` (http://localhost:8020, docs en `/docs`) | FastAPI |
| `worker` | Celery (concurrencia 2, `acks_late`, reintentos) |
| `redis` | Broker/backend de la cola |
| `postgres` | Persistencia de documentos y resultados |

Demo en 10 segundos:

```bash
make demo
# Sube data/samples/factura_ejemplo.txt y devuelve:
# {"status": "done", "confidence": 1.0, "fields": {"invoice_number": "2026-0147",
#   "total_amount": 6050.0, "iban": "ES9121000418450200051332", ...},
#  "validation": {"emitter_tax_id_valid": true, "amounts_consistent": true, ...}}
```

Con un PDF real: `curl -X POST http://localhost:8020/documents -F "file=@factura.pdf"`.

Sin Docker (modo síncrono + SQLite): `make install && make run`.

## ⚙️ Configuración

| Variable | Por defecto | Descripción |
|---|---|---|
| `DOCU_DATABASE_URL` | `sqlite:///./data/docuintel.db` | SQLAlchemy URL (PostgreSQL en Docker) |
| `DOCU_STORAGE_DIR` | `data/uploads` | Volumen compartido api↔worker |
| `DOCU_SYNC_PROCESSING` | `false` | `true` = procesa en el request (dev/tests) |
| `DOCU_CELERY_BROKER_URL` | `redis://redis:6379/0` | Broker Celery |
| `DOCU_OCR_LANGUAGE` | `spa` | Idioma Tesseract |
| `OMP_THREAD_LIMIT` | `1` | Hilos de cada proceso de Tesseract. Con más, y la CPU acotada o repartida entre workers, los hilos se estorban y el OCR se alarga hasta agotar su plazo. Los dos compose la pasan a `api` y `worker` si está en el entorno o en `.env` |
| `DOCU_MAX_UPLOAD_MB` | `15` | Límite de subida |
| `DOCU_MAX_PDF_PAGES` | `50` | Páginas máximas de las que se extrae texto de un PDF |
| `DOCU_DELETE_UPLOADS_AFTER_PROCESSING` | `true` | Borra el fichero subido al terminar el procesado (datos personales) |

## ✅ Tests automatizados

```bash
make install && make test
```

Cobertura: **validadores fiscales** (DNI/NIE con letra de control correcta e incorrecta, CIF con algoritmo oficial, IBAN mod-97 y longitudes por país, coherencia de importes — 17 casos), **parser** (formatos de importe español/anglosajón, 3 formatos de fecha, factura completa campo a campo), **pipeline** (factura válida → confianza ≥ 0.8; total manipulado → `amounts_consistent=false` y revisión; IBAN con una errata → revisión con su motivo, y un CUPS sin IBAN no; documento sin datos → baja confianza; formato no soportado) y **API end-to-end** (subida→consulta con campos extraídos, 415/422/404, listado filtrado y stats). Sin OCR ni servicios externos en tests: rápidos y deterministas.

## 🔁 CI/CD (GitHub Actions)

- **`ci.yml`**: en cada push/PR invoca el workflow reutilizable [`python-ci`](https://github.com/jaisato/.github/blob/main/.github/workflows/python-ci.yml) de `jaisato/.github`: `ruff` + `pytest` + build Docker de validación. El fichero solo contiene las entradas propias del repo (versión de Python, comando de instalación, flags).
- **`deploy.yml`** (tag `vX.Y.Z`): build+push a **GHCR** → túnel **WireGuard** → SSH al VPS netcup → `deploy.sh` (pull, up, smoke test, rollback). La misma imagen sirve para `api` y `worker`.

## 🏭 Despliegue a producción (VPS netcup + VPN)

Guía completa: [`deploy/DESPLIEGUE_NETCUP.md`](deploy/DESPLIEGUE_NETCUP.md). Resumen: `setup-vps.sh` (Docker+ufw+WireGuard) → peers VPN → login GHCR → clonar en `/opt/docuintel-facturas` → `.env` (contraseña de PostgreSQL, `DOCU_API_KEY`, owner) → `TAG=latest ./deploy/scripts/deploy.sh` → secretos en GitHub → desplegar con tags. API solo accesible por VPN tras Caddy TLS. Escalar procesado = `docker compose up -d --scale worker=4`.

## 🔐 Seguridad y robustez

- Workers con `acks_late` + reintentos: un documento no se pierde si el worker cae. Si el proceso
  que lo procesaba muere (OOM, SIGKILL) o agota el límite duro de Celery, la señal `task_failure`
  lo deja en `error` en vez de en `processing` para siempre. Un fallo de la BD en el worker
  (Postgres reiniciándose) se reintenta dos veces, tras esperar 5 y 10 s, antes de darlo por fallido.
- Validación estricta de formato/tamaño antes de tocar disco; contenedores non-root. El límite de
  `DOCU_MAX_UPLOAD_MB` se aplica al cuerpo de la petición antes de parsear el multipart: un
  `Content-Length` mayor es un 413 sin leer nada, y sin él (chunked) se corta al pasarse.
- OCR acotado: los PDF escaneados se rasterizan página a página, en grises y con los dpi
  rebajados para que ninguna página pase de 40 Mpx (un PDF de pocos KB puede declarar páginas
  de 5 × 5 m). El tamaño de cada página se le pregunta a poppler (`pdfinfo`), que es quien la
  rasteriza: pypdf no lee igual un PDF con claves repetidas. Se rasteriza el CropBox, lo que
  muestra un visor, y una página que no cabe ni a 1 dpi se rechaza. Las imágenes solo se
  decodifican como PNG, JPEG o TIFF (`.tif` o `.tiff`; de un TIFF de varias páginas se leen todas, hasta
  `DOCU_MAX_OCR_PAGES`, el tope de los PDF escaneados), y pdfinfo, pdftoppm y tesseract corren todos con timeout
  para que no sigan vivos tras el límite de Celery (a pdftoppm se le llama directamente:
  `pdf2image` ejecutaba antes, por su cuenta, un `pdfinfo` sin plazo).
- Los ficheros nunca salen del VPS (requisito habitual de cumplimiento en banca/seguros).
- Postgres con healthcheck como *gate* de arranque; backups de volúmenes documentados.

## 🗺️ Posibles extensiones

Extracción con LLM local como *fallback* de los regex (interfaz ya aislada), clasificación de tipo documental (factura/recibo/contrato), cola de revisión humana con UI, export a formato FacturaE/SII de la AEAT, y métricas Prometheus por etapa del pipeline.

---
*Proyecto de portfolio orientado a roles **NLP Engineer / AI Engineer** en banca, seguros y consultoría. Licencia MIT.*
