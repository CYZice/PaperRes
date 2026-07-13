from io import BytesIO
from pathlib import Path

import pytest

from app.core.config import Settings
from app.schemas.discovery import DiscoveryDownloadCandidate
from app.services.discovery_download_storage import DiscoveryDownloadStorage
from app.services.discovery_service import DiscoveryService
from app.services.pdf_download_service import PdfDownloadError, PdfDownloadService
from app.services.remote_import_service import RemoteImportService


class FakeResponse:
    def __init__(self, payload=None, *, content=b"", status_code=200, headers=None):
        self._payload = payload
        self.content = content
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=1024):
        del chunk_size
        yield self.content

    def close(self):
        pass


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


class FakeCosNotFoundError(Exception):
    def get_status_code(self):
        return 404


class FakeCosClient:
    def __init__(self):
        self.objects = {}
        self.uploads = []
        self.puts = []

    def head_object(self, *, Bucket, Key):
        del Bucket
        if Key not in self.objects:
            raise FakeCosNotFoundError()

    def upload_file(self, *, Bucket, Key, LocalFilePath):
        del Bucket
        self.uploads.append(Key)
        self.objects[Key] = Path(LocalFilePath).read_bytes()

    def put_object(self, *, Bucket, Key, Body, ContentType):
        del Bucket, ContentType
        self.puts.append(Key)
        self.objects[Key] = Body

    def get_object(self, *, Bucket, Key):
        del Bucket
        return {"Body": BytesIO(self.objects[Key])}


def openalex_work():
    return {
        "id": "https://openalex.org/W123",
        "doi": "https://doi.org/10.1000/example",
        "display_name": "An open paper",
        "publication_year": 2025,
        "publication_date": "2025-01-02",
        "type": "article",
        "language": "en",
        "cited_by_count": 12,
        "authorships": [
            {
                "author": {
                    "display_name": "Ada Example",
                    "orcid": "https://orcid.org/0000-0000-0000-0001",
                }
            }
        ],
        "ids": {"arxiv": "https://arxiv.org/abs/2501.00001"},
        "abstract_inverted_index": {"Open": [0], "science": [1]},
        "open_access": {"is_oa": True, "oa_status": "gold"},
        "best_oa_location": {
            "pdf_url": "https://example.org/paper.pdf",
            "landing_page_url": "https://example.org/paper",
            "license": "cc-by",
            "version": "publishedVersion",
            "is_oa": True,
            "source": {"display_name": "Example Journal", "type": "journal"},
        },
        "locations": [],
    }


def test_openalex_search_is_normalized_and_keeps_cursor():
    session = FakeSession(
        [FakeResponse({"meta": {"count": 1, "next_cursor": "next"}, "results": [openalex_work()]})]
    )
    service = DiscoveryService(
        Settings(app_env="test", openalex_api_key="key"), session=session
    )

    result = service.search_openalex("open science", page_size=25, cursor="*")

    assert result.total == 1
    assert result.next_cursor == "next"
    assert result.items[0].external_id == "W123"
    assert result.items[0].doi == "10.1000/example"
    assert result.items[0].arxiv_id == "2501.00001"
    assert result.items[0].abstract == "Open science"
    assert result.items[0].download_candidates[0].access == "commercial_allowed"
    assert session.calls[0][1]["params"]["api_key"] == "key"


def test_registered_provider_dispatches_search_and_resolve():
    session = FakeSession(
        [
            FakeResponse({"meta": {"count": 1}, "results": [openalex_work()]}),
            FakeResponse(openalex_work()),
        ]
    )
    service = DiscoveryService(Settings(app_env="test"), session=session)

    searched = service.search("openalex", "open science")
    resolved = service.resolve(source="openalex", external_id="W123")

    assert searched.source == resolved.source == "openalex"
    assert resolved.external_id == "W123"


def test_resolve_adds_unpaywall_candidate_and_deduplicates_urls():
    work = openalex_work()
    session = FakeSession(
        [
            FakeResponse(work),
            FakeResponse(
                {
                    "best_oa_location": {
                        "url_for_pdf": "https://repository.example/paper.pdf",
                        "url_for_landing_page": "https://repository.example/paper",
                        "license": "cc-by-nc",
                        "version": "acceptedVersion",
                        "host_type": "repository",
                    },
                    "oa_locations": [
                        {
                            "url_for_pdf": "https://example.org/paper.pdf",
                            "license": "cc-by",
                            "version": "publishedVersion",
                            "host_type": "publisher",
                        }
                    ],
                }
            ),
        ]
    )
    service = DiscoveryService(
        Settings(app_env="test", unpaywall_email="research@example.org"), session=session
    )

    paper = service.resolve(openalex_id="W123")

    assert len(paper.download_candidates) == 2
    assert {candidate.provider for candidate in paper.download_candidates} == {
        "openalex",
        "unpaywall",
    }
    assert any(candidate.access == "noncommercial_only" for candidate in paper.download_candidates)


def test_pdf_download_rejects_private_network_before_request(tmp_path):
    session = FakeSession([])
    service = PdfDownloadService(
        Settings(app_env="test", discovery_download_root=str(tmp_path)),
        session=session,
        resolver=lambda *_args: [(None, None, None, None, ("127.0.0.1", 443))],
    )
    candidate = DiscoveryDownloadCandidate(
        provider="openalex",
        url="https://localhost/paper.pdf",
        access="commercial_allowed",
        is_oa=True,
    )

    with pytest.raises(PdfDownloadError, match="public network"):
        service.download("W123", candidate)

    assert session.calls == []


def test_pdf_download_fake_ip_dns_requires_opt_in_and_never_allows_ip_literal(tmp_path):
    def resolver(*_args):
        return [(None, None, None, None, ("198.18.1.120", 443))]

    candidate = DiscoveryDownloadCandidate(
        provider="openalex",
        url="https://aclanthology.org/paper.pdf",
        access="commercial_allowed",
        is_oa=True,
    )
    blocked = PdfDownloadService(
        Settings(app_env="test", discovery_download_root=str(tmp_path)),
        session=FakeSession([]),
        resolver=resolver,
    )
    with pytest.raises(PdfDownloadError, match="public network"):
        blocked.download("W123", candidate)

    fake_ip_candidate = candidate.model_copy(update={"url": "https://198.18.1.120/paper.pdf"})
    opted_in = PdfDownloadService(
        Settings(
            app_env="test",
            discovery_download_root=str(tmp_path),
            discovery_allow_fake_ip_dns=True,
        ),
        session=FakeSession([]),
        resolver=resolver,
    )
    with pytest.raises(PdfDownloadError, match="must not contain"):
        opted_in.download("W123", fake_ip_candidate)


def test_pdf_download_validates_and_stores_by_sha256(tmp_path):
    pdf = b"%PDF-1.7\nexample"
    session = FakeSession(
        [FakeResponse(content=pdf, headers={"Content-Type": "application/pdf"})]
    )
    service = PdfDownloadService(
        Settings(app_env="test", discovery_download_root=str(tmp_path)),
        session=session,
        resolver=lambda *_args: [(None, None, None, None, ("93.184.216.34", 443))],
    )
    candidate = DiscoveryDownloadCandidate(
        provider="unpaywall",
        url="https://example.org/paper.pdf",
        access="commercial_allowed",
        license="cc-by",
        is_oa=True,
    )

    result = service.download("W123", candidate)

    path = Path(tmp_path, result.storage_key.removeprefix("downloads/"))
    assert path.read_bytes() == pdf
    assert path.suffix == ".pdf"
    assert Path(str(path).removesuffix(".pdf") + ".json").is_file()
    assert result.size_bytes == len(pdf)


def test_pdf_download_stores_to_cos_and_deduplicates_by_object_key(tmp_path):
    pdf = b"%PDF-1.7\nexample"
    client = FakeCosClient()
    settings = Settings(
        app_env="test",
        discovery_storage_provider="cos",
        cos_bucket="papers-1234567890",
        cos_region="ap-shanghai",
        cos_secret_id="test-id",
        cos_secret_key="test-key",
        cos_prefix="literature-kb",
    )
    storage = DiscoveryDownloadStorage(settings, cos_client=client)
    candidate = DiscoveryDownloadCandidate(
        provider="openalex",
        url="https://example.org/paper.pdf",
        access="commercial_allowed",
        license="cc-by",
        is_oa=True,
    )

    def download_once():
        return PdfDownloadService(
            settings,
            session=FakeSession([FakeResponse(content=pdf)]),
            resolver=lambda *_args: [(None, None, None, None, ("93.184.216.34", 443))],
            storage=storage,
        ).download("W123", candidate, doi="10.1000/example", title="An open paper")

    first = download_once()
    second = download_once()
    object_key = f"literature-kb/{first.storage_key}"

    assert client.objects[object_key] == pdf
    assert client.uploads == [object_key]
    assert client.puts == [
        f"literature-kb/{first.metadata_key}",
        f"literature-kb/{second.metadata_key}",
    ]
    assert first.duplicate is False
    assert second.duplicate is True


def test_cos_bucket_endpoint_is_normalized_for_the_tencent_sdk():
    settings = Settings(
        app_env="test",
        discovery_storage_provider="cos",
        cos_bucket="gibbs-papers-1334037784",
        cos_endpoint="https://gibbs-papers-1334037784.cos.ap-shanghai.myqcloud.com/",
    )

    assert DiscoveryDownloadStorage(settings)._sdk_endpoint() == "cos.ap-shanghai.myqcloud.com"


def test_cos_staged_pdf_can_be_streamed_back_for_ingestion(tmp_path):
    client = FakeCosClient()
    settings = Settings(
        app_env="test",
        discovery_storage_provider="cos",
        cos_bucket="papers-1234567890",
        cos_region="ap-shanghai",
        cos_secret_id="test-id",
        cos_secret_key="test-key",
        cos_prefix="literature-kb",
    )
    storage = DiscoveryDownloadStorage(settings, cos_client=client)
    client.objects["literature-kb/downloads/example.pdf"] = b"%PDF-1.7\nstaged"
    target = tmp_path / "restored.pdf"

    storage.download_to_path("downloads/example.pdf", target)

    assert target.read_bytes() == b"%PDF-1.7\nstaged"


@pytest.mark.parametrize(
    ("access", "license_value", "expected"),
    [
        ("commercial_allowed", "cc-by", "allowed"),
        ("noncommercial_only", "cc-by-nc", "confirmation_required"),
        ("open_license_other", "cc-by-nd", "confirmation_required"),
        ("unknown", None, "confirmation_required"),
        ("restricted", None, "blocked"),
    ],
)
def test_license_policy_is_explicit(access, license_value, expected):
    candidate = DiscoveryDownloadCandidate(
        provider="openalex",
        url="https://example.org/paper.pdf",
        access=access,
        license=license_value,
        is_oa=access != "restricted",
    )

    assert DiscoveryService.license_policy(candidate) == expected


def test_remote_import_does_not_persist_source_url_query_or_fragment():
    assert (
        RemoteImportService._clean_url(
            "https://repository.example/paper?signature=secret#download"
        )
        == "https://repository.example/paper"
    )


def test_pdf_download_rejects_non_pdf_body(tmp_path):
    session = FakeSession(
        [FakeResponse(content=b"<html>sign in</html>", headers={"Content-Type": "text/html"})]
    )
    service = PdfDownloadService(
        Settings(app_env="test", discovery_download_root=str(tmp_path)),
        session=session,
        resolver=lambda *_args: [(None, None, None, None, ("93.184.216.34", 443))],
    )
    candidate = DiscoveryDownloadCandidate(
        provider="openalex",
        url="https://example.org/login",
        access="commercial_allowed",
        is_oa=True,
    )

    with pytest.raises(PdfDownloadError, match="valid PDF"):
        service.download("W123", candidate)

    assert not list(tmp_path.glob("*.pdf"))
