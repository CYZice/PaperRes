from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.models.paper import Paper
from app.models.paper_identifier import PaperIdentifier
from app.schemas.discovery import DiscoveryDownloadCandidate, DiscoveryPaper
from app.services.discovery_service import DiscoveryError
from app.services.ingestion_service import IngestionService
from app.services.pdf_download_service import PdfDownloadError
from app.services.remote_import_service import RemoteImportResult, RemoteImportService


class Db:
    def commit(self):
        pass


def paper(source: str) -> DiscoveryPaper:
    return DiscoveryPaper(
        source=source,
        external_id=f"{source}-id",
        title="Paper",
        download_candidates=[DiscoveryDownloadCandidate(
            provider=source,
            url=f"https://example.org/{source}.pdf",
            license="cc-by",
            access="commercial_allowed",
            is_oa=True,
            version="publishedVersion",
        )],
    )


def test_auto_import_falls_back_but_explicit_source_does_not(monkeypatch):
    class Discovery:
        def __init__(self, _settings):
            pass

        def resolve(self, *, source, external_id):
            del external_id
            return paper(source)

        @staticmethod
        def license_policy(_candidate):
            return "allowed"

        @staticmethod
        def import_candidate_rank(_candidate):
            return (0,)

        @staticmethod
        def source_candidate_rank(_candidate, source):
            return ({"core": 0, "arxiv": 1}.get(source, 9),)

    monkeypatch.setattr("app.services.remote_import_service.DiscoveryService", Discovery)
    service = RemoteImportService(Db(), Settings(app_env="test"))
    imported = Paper(paper_id="paper_1", title="Paper")

    def run_one(_task, _discovery, _paper, source, _acknowledged):
        if source == "core":
            raise PdfDownloadError("INVALID_PDF", "bad pdf")
        return RemoteImportResult(imported, False, "downloads/good.pdf")

    monkeypatch.setattr(service, "_run_resolved", run_one)
    task = SimpleNamespace(details={})
    result = service.run(
        task,
        options=[
            {"source": "core", "external_id": "core-id"},
            {"source": "arxiv", "external_id": "arxiv-id"},
        ],
        license_acknowledged=False,
    )

    assert result.paper.paper_id == "paper_1"
    assert task.details["selected_source"] == "arxiv"
    assert [item["status"] for item in task.details["source_attempts"]] == ["failed", "succeeded"]

    with pytest.raises(PdfDownloadError):
        service.run(
            SimpleNamespace(details={}),
            options=[
                {"source": "core", "external_id": "core-id"},
                {"source": "arxiv", "external_id": "arxiv-id"},
            ],
            preferred_source="core",
            license_acknowledged=False,
        )


def test_selected_source_tries_all_records_and_records_one_final_attempt(monkeypatch):
    class Discovery:
        def __init__(self, _settings):
            pass

        def resolve(self, *, source, external_id):
            if external_id.startswith("dead"):
                raise DiscoveryError("EXTERNAL_WORK_NOT_FOUND", "gone", 404)
            return paper(source).model_copy(update={"external_id": external_id})

        @staticmethod
        def license_policy(_candidate):
            return "allowed"

        @staticmethod
        def import_candidate_rank(_candidate):
            return (0,)

        @staticmethod
        def source_candidate_rank(_candidate, source):
            return ({"core": 0, "arxiv": 1}.get(source, 9),)

    monkeypatch.setattr("app.services.remote_import_service.DiscoveryService", Discovery)
    imported = Paper(paper_id="paper_1", title="Paper")
    service = RemoteImportService(Db(), Settings(app_env="test"))
    monkeypatch.setattr(
        service,
        "_run_resolved",
        lambda *_args: RemoteImportResult(imported, False, "downloads/good.pdf"),
    )
    task = SimpleNamespace(details={})

    result = service.run(
        task,
        options=[
            {"source": "core", "external_id": "dead-1"},
            {"source": "core", "external_id": "live-1"},
            {"source": "arxiv", "external_id": "arxiv-id"},
        ],
        preferred_source="core",
        license_acknowledged=False,
    )

    assert result.paper.paper_id == "paper_1"
    assert task.details["selected_source"] == "core"
    assert task.details["source_attempts"] == [{"source": "core", "status": "succeeded"}]

    failed_task = SimpleNamespace(details={})
    with pytest.raises(DiscoveryError, match="gone"):
        service.run(
            failed_task,
            options=[
                {"source": "core", "external_id": "dead-1"},
                {"source": "core", "external_id": "dead-2"},
            ],
            preferred_source="core",
            license_acknowledged=False,
        )
    assert failed_task.details["source_attempts"] == [{
        "source": "core",
        "status": "failed",
        "error_code": "EXTERNAL_WORK_NOT_FOUND",
    }]


def test_selected_source_tries_each_candidate_and_ignores_other_source_staging(monkeypatch):
    download_calls = []
    merged = []
    imported = Paper(paper_id="paper_1", title="Paper")

    class Ingestion:
        def __init__(self, *_args):
            pass

        def find_existing(self, _metadata):
            return None

        def ingest_pdf_stream(self, *_args, **_kwargs):
            return SimpleNamespace(paper_id="paper_1", status="succeeded")

    class Download:
        def __init__(self, _settings):
            pass

        def download(self, _external_id, candidate, **_kwargs):
            download_calls.append(candidate.url)
            if candidate.url.endswith("bad.pdf"):
                raise PdfDownloadError("INVALID_PDF", "bad pdf")
            return SimpleNamespace(
                storage_key="downloads/good.pdf",
                metadata_key="downloads/good.json",
                sha256="abc",
                size_bytes=10,
                duplicate=False,
            )

    class Storage:
        def __init__(self, _settings):
            pass

        def download_to_path(self, storage_key, destination):
            merged.append(storage_key)
            destination.write_bytes(b"%PDF-1.7\n")

    class ImportDb(Db):
        def get(self, _model, _paper_id):
            return imported

    monkeypatch.setattr("app.services.remote_import_service.IngestionService", Ingestion)
    monkeypatch.setattr("app.services.remote_import_service.PdfDownloadService", Download)
    monkeypatch.setattr("app.services.remote_import_service.DiscoveryDownloadStorage", Storage)
    discovery = SimpleNamespace(
        import_candidates=lambda *_args, **_kwargs: paper("core").download_candidates,
    )
    resolved = paper("core").model_copy(update={
        "download_candidates": [
            paper("core").download_candidates[0].model_copy(
                update={"url": "https://example.org/bad.pdf"}
            ),
            paper("core").download_candidates[0].model_copy(
                update={"url": "https://example.org/good.pdf"}
            ),
        ]
    })
    discovery.import_candidates = lambda *_args, **_kwargs: resolved.download_candidates
    task = SimpleNamespace(details={
        "staging": {
            "source": "arxiv",
            "external_id": "arxiv-id",
            "storage_key": "downloads/wrong.pdf",
        }
    })

    result = RemoteImportService(ImportDb(), Settings(app_env="test"))._run_resolved(
        task, discovery, resolved, "core", False
    )

    assert result.paper.paper_id == "paper_1"
    assert download_calls == ["https://example.org/bad.pdf", "https://example.org/good.pdf"]
    assert merged == ["downloads/good.pdf"]
    assert task.details["staging"]["source"] == "core"


def test_existing_paper_is_enriched_without_downloading(monkeypatch):
    existing = Paper(paper_id="paper_1", title="Existing")
    calls = []

    class Ingestion:
        def __init__(self, *_args):
            pass

        def find_existing(self, _metadata):
            return existing

        def merge_existing(self, target, metadata, source):
            calls.append((target.paper_id, metadata["core_id"], source))

    monkeypatch.setattr("app.services.remote_import_service.IngestionService", Ingestion)

    result = RemoteImportService(Db(), Settings(app_env="test"))._run_resolved(
        SimpleNamespace(details={}), object(), paper("core"), "core", False
    )

    assert result.duplicate is True
    assert calls == [("paper_1", "core-id", "core")]


def test_merge_existing_fills_empty_metadata_and_registers_new_identifiers(tmp_path):
    class MergeDb:
        def __init__(self):
            self.added = []

        def scalar(self, _statement):
            return None

        def add(self, value):
            self.added.append(value)

    db = MergeDb()
    existing = Paper(
        paper_id="paper-existing",
        title=None,
        abstract="keep existing abstract",
        pdf_storage_key="pdfs/existing.pdf",
        metadata_provenance={"abstract": "openalex"},
    )

    IngestionService(db, str(tmp_path)).merge_existing(
        existing,
        {
            "title": "CORE title",
            "abstract": "do not replace",
            "doi": "10.1000/example",
            "arxiv_id": "2401.00001",
            "core_id": "123",
        },
        "core",
    )

    assert existing.title == "CORE title"
    assert existing.abstract == "keep existing abstract"
    assert existing.pdf_storage_key == "pdfs/existing.pdf"
    assert existing.metadata_provenance["title"] == "core"
    assert {
        (item.identifier_type, item.normalized_value)
        for item in db.added
        if isinstance(item, PaperIdentifier)
    } == {
        ("doi", "10.1000/example"),
        ("arxiv", "2401.00001"),
        ("core", "123"),
    }
