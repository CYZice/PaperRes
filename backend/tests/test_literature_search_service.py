from types import SimpleNamespace

from app.core.config import Settings
from app.models.paper import Paper
from app.schemas.discovery import (
    DiscoveryDownloadCandidate,
    DiscoveryPaper,
    DiscoverySearchResponse,
)
from app.schemas.v1 import LiteratureSearchRequest
from app.services.discovery_service import DiscoveryError
from app.services.literature_search_service import LiteratureSearchService
from app.services.paper_search_service import PaperSearchResult, PaperSearchService


class FakeRedis:
    def __init__(self):
        self.values = {}

    def ping(self):
        return True

    def get(self, key):
        return self.values.get(key)

    def setex(self, key, _ttl, value):
        self.values[key] = value


class FakeDb:
    def scalars(self, _statement):
        return SimpleNamespace(all=lambda: [])


def remote_paper() -> DiscoveryPaper:
    return DiscoveryPaper(
        external_id="W123",
        doi="10.1000/example",
        title="An open paper",
        year=2025,
        open_access=True,
        download_candidates=[
            DiscoveryDownloadCandidate(
                provider="openalex",
                url="https://example.org/paper.pdf",
                license="cc-by",
                access="commercial_allowed",
                is_oa=True,
            )
        ],
    )


def test_fusion_merges_exact_doi_and_prefers_local_identity():
    local = Paper(
        paper_id="paper_1",
        title="An open paper",
        doi="10.1000/example",
        year=2025,
        parse_status="succeeded",
        evidence_status="ready",
        embedding_status="ready",
    )
    service = LiteratureSearchService(
        FakeDb(), Settings(app_env="test"), redis_client=FakeRedis()
    )

    hits = service._fuse(
        [PaperSearchResult(local, 0.9, ["title"])], [remote_paper()]
    )

    assert len(hits) == 1
    assert hits[0].identity_key == "doi:10.1000/example"
    assert hits[0].local_paper is local
    assert {origin["source"] for origin in hits[0].origins} == {"local", "openalex"}
    assert hits[0].remote["license_policy"] == "allowed"


def test_similar_title_is_only_marked_as_possible_duplicate():
    local = Paper(
        paper_id="paper_1",
        title="Retrieval Augmented Generation for Science",
        year=2025,
    )
    remote = remote_paper().model_copy(
        update={
            "external_id": "W999",
            "doi": "10.1000/different",
            "title": "Retrieval-Augmented Generation for Science",
        }
    )
    service = LiteratureSearchService(
        FakeDb(), Settings(app_env="test"), redis_client=FakeRedis()
    )

    hits = service._fuse([PaperSearchResult(local, 0.9, ["title"])], [remote])

    assert len(hits) == 2
    remote_hit = next(hit for hit in hits if hit.remote)
    assert remote_hit.possible_duplicate is True
    assert remote_hit.local_paper is None


def test_remote_failure_returns_local_results_as_partial(monkeypatch):
    local = Paper(
        paper_id="paper_1",
        title="Local result",
        parse_status="succeeded",
        evidence_status="ready",
        embedding_status="ready",
    )

    class UnavailableDiscovery:
        def search_openalex(self, *_args, **_kwargs):
            raise DiscoveryError("UPSTREAM_UNAVAILABLE", "offline", retryable=True)

    monkeypatch.setattr(
        PaperSearchService,
        "search",
        lambda *_args, **_kwargs: ([PaperSearchResult(local, 1.0, ["title"])], False),
    )
    service = LiteratureSearchService(
        FakeDb(),
        Settings(app_env="test"),
        discovery=UnavailableDiscovery(),
        redis_client=FakeRedis(),
    )

    result = service.search(LiteratureSearchRequest(query="local result"))

    assert [hit.local_paper.paper_id for hit in result["items"]] == ["paper_1"]
    assert result["partial"] is True
    assert result["source_status"][1]["status"] == "unavailable"


def test_remote_failure_uses_stale_cache():
    class Discovery:
        fail = False

        def search_openalex(self, *_args, **_kwargs):
            if self.fail:
                raise DiscoveryError("UPSTREAM_UNAVAILABLE", "offline", retryable=True)
            return DiscoverySearchResponse(items=[remote_paper()], total=1)

    redis = FakeRedis()
    discovery = Discovery()
    service = LiteratureSearchService(
        FakeDb(),
        Settings(app_env="test"),
        discovery=discovery,
        redis_client=redis,
    )
    request = LiteratureSearchRequest(query="open paper", sources=["openalex"])
    first, first_status = service._remote_page(request, "*")
    fresh_key = next(key for key in redis.values if ":fresh:" in key)
    redis.values.pop(fresh_key)
    discovery.fail = True

    cached, cached_status = service._remote_page(request, "*")

    assert first.items[0].external_id == cached.items[0].external_id
    assert first_status["status"] == "ok"
    assert cached_status["status"] == "stale_cache"
    assert cached_status["cache"] == "stale"
