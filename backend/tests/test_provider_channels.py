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
