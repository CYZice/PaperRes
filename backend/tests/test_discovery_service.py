from pathlib import Path

import pytest

from app.core.config import Settings
from app.schemas.discovery import DiscoveryDownloadCandidate
from app.services.discovery_service import DiscoveryService
from app.services.pdf_download_service import PdfDownloadError, PdfDownloadService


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
