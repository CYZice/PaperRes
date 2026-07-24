import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.models.harvest import CorpusDocument, HarvestCredential
from app.services.harvest_service import (
    HarvestCredentialService,
    HarvestError,
    HarvestService,
)
from app.services.harvest_tasks import harvest_rq_job_id


def settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "app_env": "test",
        "admin_secrets_master_key": base64.b64encode(b"h" * 32).decode(),
        "discovery_download_root": str(tmp_path),
        "harvest_cli_enabled": True,
    }
    values.update(overrides)
    return Settings(**values)


def test_high_recall_topic_filters_do_not_add_license_or_content_gates(tmp_path):
    value = HarvestService._works_filter(
        {"level": "subfield", "openalex_id": "https://openalex.org/subfields/2505"},
        {
            "year_from": 2015,
            "year_to": 2026,
            "types": ["article", "review"],
            "languages": [],
        },
    )

    assert value == (
        "topics.subfield.id:2505,from_publication_date:2015-01-01,"
        "to_publication_date:2026-12-31,type:article|review"
    )
    assert "primary_topic" not in value
    assert "license" not in value
    assert "has_content" not in value


def test_openalex_pdf_candidates_keep_closed_and_unlicensed_locations():
    candidates = HarvestService._openalex_candidates(
        {
            "best_oa_location": {
                "pdf_url": "https://repo.example/a.pdf",
                "is_oa": False,
                "license": None,
            },
            "primary_location": {
                "pdf_url": "https://publisher.example/b.pdf",
                "is_oa": False,
                "license": "all-rights-reserved",
            },
            "locations": [
                {"pdf_url": "https://repo.example/a.pdf", "is_oa": True},
            ],
        }
    )

    assert [item.url for item in candidates] == [
        "https://repo.example/a.pdf",
        "https://publisher.example/b.pdf",
    ]
    assert candidates[0].license is None
    assert candidates[1].license == "all-rights-reserved"


def test_current_openalex_content_urls_pdf_field_is_supported():
    assert (
        HarvestService._content_pdf_url(
            {
                "content_urls": {
                    "pdf": "https://content.openalex.org/works/W123.pdf"
                }
            }
        )
        == "https://content.openalex.org/works/W123.pdf"
    )
    assert HarvestService._content_pdf_url(
        {"content_url": "https://content.openalex.org/works/W456.pdf"}
    ).endswith("W456.pdf")


def test_rate_limit_response_updates_dynamic_content_cost(tmp_path):
    payload = {
        "rate_limit": {
            "daily_budget_usd": 1,
            "daily_used_usd": 0.25,
            "daily_remaining_usd": 0.75,
            "prepaid_remaining_usd": 9,
            "resets_at": "2026-07-24T00:00:00Z",
            "endpoint_costs_usd": {"content": 0.0125},
        }
    }
    response = SimpleNamespace(status_code=200, json=lambda: payload)
    session = SimpleNamespace(get=lambda *args, **kwargs: response)
    service = HarvestCredentialService(settings(tmp_path), session=session)
    row = HarvestCredential(
        credential_id="harvestkey_test",
        provider="openalex",
        alias="test",
        encrypted_api_key=service.cipher.encrypt("openalex-key"),
        key_suffix="alex-key",
        key_fingerprint="fingerprint",
        status="active",
    )

    service.refresh_quota(row)

    assert row.daily_remaining_usd == 0.75
    assert row.prepaid_remaining_usd == 9
    assert row.content_cost_usd == 0.0125
    assert row.resets_at == datetime(2026, 7, 24, tzinfo=UTC)


def test_content_lease_never_uses_prepaid_balance(tmp_path):
    quota_response = SimpleNamespace(
        status_code=200,
        json=lambda: {
            "rate_limit": {
                "daily_budget_usd": 1,
                "daily_used_usd": 1,
                "daily_remaining_usd": 0,
                "prepaid_remaining_usd": 100,
                "resets_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                "endpoint_costs_usd": {"content": 0.01},
            }
        },
    )
    service = HarvestCredentialService(
        settings(tmp_path),
        session=SimpleNamespace(get=lambda *args, **kwargs: quota_response),
        redis_client=SimpleNamespace(eval=lambda *args: pytest.fail("must not reserve")),
    )
    now = datetime.now(UTC)
    row = HarvestCredential(
        credential_id="harvestkey_test",
        provider="openalex",
        alias="test",
        encrypted_api_key=service.cipher.encrypt("openalex-key"),
        key_suffix="alex-key",
        key_fingerprint="fingerprint",
        status="active",
        daily_remaining_usd=0,
        prepaid_remaining_usd=100,
        content_cost_usd=0.01,
        last_checked_at=now,
        resets_at=now + timedelta(hours=2),
    )

    class Db:
        @staticmethod
        def scalars(_statement):
            return SimpleNamespace(all=lambda: [row])

    with pytest.raises(HarvestError, match="daily free allowance") as raised:
        service.lease(Db(), "content")

    assert raised.value.code == "OPENALEX_FREE_QUOTA_EXHAUSTED"
    assert row.status == "daily_exhausted"
    assert row.prepaid_remaining_usd == 100


def test_content_batch_reserves_only_whole_files_from_daily_credit(tmp_path):
    response = SimpleNamespace(
        status_code=200,
        json=lambda: {
            "rate_limit": {
                "daily_budget_usd": 1,
                "daily_used_usd": 0.965,
                "daily_remaining_usd": 0.035,
                "prepaid_remaining_usd": 50,
                "resets_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                "endpoint_costs_usd": {"content": 0.01},
            }
        },
    )
    reservations = []
    redis_client = SimpleNamespace(
        eval=lambda *args: reservations.append(args) or 1
    )
    service = HarvestCredentialService(
        settings(tmp_path),
        session=SimpleNamespace(get=lambda *args, **kwargs: response),
        redis_client=redis_client,
    )
    row = HarvestCredential(
        credential_id="harvestkey_batch",
        provider="openalex",
        alias="batch",
        encrypted_api_key=service.cipher.encrypt("openalex-key"),
        key_suffix="alex-key",
        key_fingerprint="batch-fingerprint",
        status="active",
    )

    class Db:
        @staticmethod
        def scalars(_statement):
            return SimpleNamespace(all=lambda: [row])

    _, _, cost, units = service.lease_many(Db(), "content", 10)

    assert cost == 0.01
    assert units == 3
    assert row.daily_remaining_usd == pytest.approx(0.005)
    assert reservations[0][3] == 30_000


def test_official_cli_receives_key_only_via_environment(tmp_path, monkeypatch):
    service = HarvestService(None, settings(tmp_path))
    document = CorpusDocument(
        document_id="corpus_test",
        provider="openalex",
        external_id="W123",
        metadata_payload={},
    )
    observed = {}
    sentinel = object()

    monkeypatch.setattr("app.services.harvest_service.shutil.which", lambda _: "openalex")

    def run(command, **kwargs):
        observed["command"] = command
        observed["env"] = kwargs["env"]
        output = Path(command[command.index("--output") + 1])
        nested = output / "W12"
        nested.mkdir()
        (nested / "W123.pdf").write_bytes(b"%PDF-1.7\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("app.services.harvest_service.subprocess.run", run)
    monkeypatch.setattr(service, "_store_cli_pdf", lambda *_args: sentinel)

    result = service._download_openalex_content(document, "secret-openalex-key")

    assert result is sentinel
    assert "--stdin" in observed["command"]
    assert "--content" in observed["command"]
    assert "secret-openalex-key" not in observed["command"]
    assert observed["env"]["OPENALEX_API_KEY"] == "secret-openalex-key"


def test_harvest_rq_job_id_uses_only_rq_safe_separators():
    job_id = harvest_rq_job_id(
        "harvest",
        "import",
        "harvestitem_123",
        "batch_456",
    )

    assert job_id == "harvest-import-harvestitem_123-batch_456"
    assert ":" not in job_id
