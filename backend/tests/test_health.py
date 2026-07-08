from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


def test_health_check() -> None:
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_settings_load_defaults() -> None:
    settings = get_settings()

    assert settings.app_name == "Literature KB"
    assert settings.database_url.startswith("postgresql+psycopg://")

