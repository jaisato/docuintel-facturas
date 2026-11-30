"""Configuracion 12-factor. Prefijo de entorno: DOCU_."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DOCU_", env_file=".env", extra="ignore")

    app_name: str = "docuintel-facturas"
    environment: str = "dev"
    log_level: str = "INFO"

    # Persistencia
    database_url: str = "sqlite:///./data/docuintel.db"
    storage_dir: str = "data/uploads"

    # Procesado asincrono. Si sync_processing=True el documento se procesa en el
    # propio request (tests / entornos sin worker). En Docker se usa Celery+Redis.
    sync_processing: bool = False
    celery_broker_url: str = "redis://redis:6379/0"
    celery_result_backend: str = "redis://redis:6379/1"

    # Limites y seguridad
    max_upload_mb: int = 15
    api_key: str | None = None

    # Umbral minimo de texto extraible antes de recurrir a OCR (PDF escaneado)
    min_pdf_text_chars: int = 50
    ocr_language: str = "spa"
    # Paginas maximas a rasterizar en PDFs escaneados (y a leer de un TIFF de varias
    # paginas): cada pagina a 300 dpi ocupa ~25 MB en memoria, y un PDF de pocos KB
    # puede declarar miles de paginas.
    max_ocr_pages: int = 10
    # Paginas maximas de las que se extrae texto con pypdf: un PDF pequeno puede
    # declarar miles de paginas y ocupar el worker (o el request en modo sincrono)
    # hasta el limite de tiempo. Una factura no pasa de unas pocas.
    max_pdf_pages: int = 50
    # Las facturas contienen datos personales y fiscales: una vez procesado el
    # documento (con exito o con error) el fichero subido ya no se usa y se borra.
    delete_uploads_after_processing: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
