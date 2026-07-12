import base64
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.routes import admin
from app.core.config import Settings
from app.models.operational_control import (
    ProviderChannel,
    ProviderConfig,
    ProviderCredential,
    ProviderRoleBinding,
)


class RedisStub:
    def incr(self, _key):
        return 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for table in (
        ProviderConfig.__table__,
        ProviderChannel.__table__,
        ProviderRoleBinding.__table__,
        ProviderCredential.__table__,
    ):
        table.create(engine)
    with Session(engine) as session:
        yield session


def settings(master_key: bool = True) -> Settings:
    key = base64.b64encode(b"k" * 32).decode() if master_key else None
    return Settings(app_env="test", admin_secrets_master_key=key)


def test_channel_creation_shares_one_key_across_roles(db, monkeypatch):
    monkeypatch.setattr(admin, "get_settings", settings)
    monkeypatch.setattr(admin, "_connection", RedisStub)
    monkeypatch.setattr(admin, "_audit", lambda *_args, **_kwargs: None)
    body = admin.ChannelCreate(
        name="DashScope",
        base_url="https://example.test/v1",
        roles=[
            admin.ChannelRole(role="embedding", model="embed"),
            admin.ChannelRole(role="rerank", model="rerank", timeout_seconds=2),
        ],
        keys=[admin.CredentialCreate(alias="primary", api_key="sk-test-key")],
    )

    result = admin.create_provider_channel(body, SimpleNamespace(headers={}), db)

    channel = db.scalar(select(ProviderChannel))
    credential = db.scalar(select(ProviderCredential))
    assert result["key_count"] == 1
    assert {item["role"] for item in result["roles"]} == {"embedding", "rerank"}
    assert credential.channel_id == channel.channel_id
    assert credential.provider_config_id is None
    assert "sk-test-key" not in str(result)


def test_channel_key_storage_requires_master_key(db, monkeypatch):
    monkeypatch.setattr(admin, "get_settings", lambda: settings(False))

    with pytest.raises(HTTPException) as raised:
        admin._add_channel_key(
            db, "channel_1", admin.CredentialCreate(alias="primary", api_key="sk-test-key")
        )

    assert raised.value.status_code == 503
    assert raised.value.detail["code"] == "ADMIN_MASTER_KEY_NOT_CONFIGURED"


def test_same_key_can_be_added_to_independent_role_pools(db, monkeypatch):
    monkeypatch.setattr(admin, "get_settings", settings)
    monkeypatch.setattr(admin, "_connection", RedisStub)
    monkeypatch.setattr(admin, "_audit", lambda *_args, **_kwargs: None)
    request = SimpleNamespace(headers={})
    body = admin.ProviderPatch(
        provider="dashscope", base_url="https://example.test/v1", model="model", timeout_seconds=60,
        max_concurrency=1, breaker_threshold=5, breaker_cooldown_seconds=60,
    )
    admin.update_provider("embedding", body, request, db)
    admin.update_provider("rerank", body, request, db)

    first = admin.add_provider_key("embedding", admin.CredentialCreate(alias="primary", api_key="sk-shared-key"), request, db)
    second = admin.add_provider_key("rerank", admin.CredentialCreate(alias="primary", api_key="sk-shared-key"), request, db)

    assert first["key_suffix"] == second["key_suffix"]


def test_provider_setup_creates_config_and_multiple_keys_atomically(db, monkeypatch):
    monkeypatch.setattr(admin, "get_settings", settings)
    monkeypatch.setattr(admin, "_connection", RedisStub)
    monkeypatch.setattr(admin, "_audit", lambda *_args, **_kwargs: None)
    body = admin.ProviderSetup(
        provider="dashscope",
        base_url="https://example.test/v1",
        model="embed-model",
        timeout_seconds=60,
        max_concurrency=2,
        keys=[
            admin.CredentialCreate(alias="primary", api_key="sk-primary-key"),
            admin.CredentialCreate(alias="backup", api_key="sk-backup-key"),
        ],
    )

    result = admin.setup_provider("embedding", body, SimpleNamespace(headers={}), db)

    config = db.scalar(select(ProviderConfig).where(ProviderConfig.role == "embedding"))
    credentials = db.scalars(
        select(ProviderCredential).where(ProviderCredential.provider_config_id == config.provider_config_id)
    ).all()
    assert result["key_count_added"] == 2
    assert {credential.alias for credential in credentials} == {"primary", "backup"}
    assert all("sk-" not in credential.encrypted_api_key for credential in credentials)


def test_manual_key_probe_updates_health_state(db, monkeypatch):
    monkeypatch.setattr(admin, "get_settings", settings)
    monkeypatch.setattr(admin, "_connection", RedisStub)
    monkeypatch.setattr(admin, "_audit", lambda *_args, **_kwargs: None)
    request = SimpleNamespace(headers={})
    body = admin.ProviderPatch(
        provider="dashscope", base_url="https://example.test/v1", model="model", timeout_seconds=60,
        max_concurrency=1, breaker_threshold=5, breaker_cooldown_seconds=60,
    )
    admin.update_provider("embedding", body, request, db)
    key = admin.add_provider_key("embedding", admin.CredentialCreate(alias="primary", api_key="sk-health-key"), request, db)

    monkeypatch.setattr(admin, "_provider_probe", lambda *_args: (SimpleNamespace(status_code=200), "embedding"))
    result = admin.test_provider_key(key["credential_id"], db)
    assert result["healthy"] is True
    assert result["credential"]["health"] == "healthy"

    monkeypatch.setattr(admin, "_provider_probe", lambda *_args: (SimpleNamespace(status_code=401), "embedding"))
    result = admin.test_provider_key(key["credential_id"], db)
    assert result["healthy"] is False
    assert result["credential"]["health"] == "disabled"
