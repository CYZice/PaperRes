from fastapi.testclient import TestClient

from app import main
from app.core.config import Settings


def test_agent_token_cannot_access_admin_routes(monkeypatch):
    monkeypatch.setattr(
        main,
        "get_settings",
        lambda: Settings(app_env="test", api_auth_token="agent-token", admin_api_token="admin-token"),
    )
    client = TestClient(main.create_app())

    response = client.get(
        "/api/v1/admin/overview",
        headers={"Authorization": "Bearer agent-token"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "ADMIN_UNAUTHORIZED"
