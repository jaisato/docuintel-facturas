from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docuintel.api.main import create_app
from docuintel.config import Settings

SAMPLE = Path(__file__).parent.parent / "data" / "samples" / "factura_ejemplo.txt"


@pytest.fixture()
def sample_invoice_text() -> str:
    return SAMPLE.read_text(encoding="utf-8")


@pytest.fixture()
def client(tmp_path):
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path}/test.db",
        storage_dir=str(tmp_path / "uploads"),
        sync_processing=True,
    )
    app = create_app(settings)
    with TestClient(app) as c:
        yield c
