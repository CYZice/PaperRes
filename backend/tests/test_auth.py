from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def make_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_auth_disabled_when_token_is_not_configured(monkeypatch) -> None:
    monkeypatch.setattr("app.main.get_settings", lambda: make_settings(api_auth_token=None))

    response = TestClient(create_app()).post("/papers/batch_ingest")

    assert response.status_code == 501


def test_auth_allows_health_without_token_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings", lambda: make_settings(api_auth_token="secret-token")
    )

    response = TestClient(create_app()).get("/health")

    assert response.status_code == 200


def test_auth_rejects_missing_or_wrong_token(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings", lambda: make_settings(api_auth_token="secret-token")
    )

    client = TestClient(create_app())
    missing = client.post("/papers/batch_ingest")
    wrong = client.post("/papers/batch_ingest", headers={"Authorization": "Bearer wrong-token"})

    assert missing.status_code == 401
    assert missing.json() == {"detail": "Missing or invalid API token."}
    assert missing.headers["www-authenticate"] == "Bearer"
    assert wrong.status_code == 401


def test_auth_accepts_correct_bearer_token(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings", lambda: make_settings(api_auth_token="secret-token")
    )

    response = TestClient(create_app()).post(
        "/papers/batch_ingest", headers={"Authorization": "Bearer secret-token"}
    )

    assert response.status_code == 501
