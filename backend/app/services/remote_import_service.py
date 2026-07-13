from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.services.discovery_download_storage import DiscoveryDownloadStorage
from app.services.discovery_service import DiscoveryService
from app.services.ingestion_service import IngestionService
from app.services.pdf_download_service import PdfDownloadService


@dataclass(slots=True)
class RemoteImportResult:
    paper: Paper
    duplicate: bool
    staged_storage_key: str | None


class RemoteImportService:
    """Resolve, stage and register one confirmed remote paper."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def run(
        self,
        task: PaperTask,
        *,
        source: str = "openalex",
        external_id: str,
        license_acknowledged: bool,
    ) -> RemoteImportResult:
        discovery = DiscoveryService(self.settings)
        paper = discovery.resolve(source=source, external_id=external_id)
        metadata = self._metadata(paper)
        ingestion = IngestionService(
            self.db, self.settings.storage_root, self.settings.max_upload_bytes
        )
        existing = ingestion.find_existing(metadata)
        if existing:
            return RemoteImportResult(existing, True, None)

        candidate = discovery.choose_import_candidate(
            paper, license_acknowledged=license_acknowledged
        )
        details = dict(task.details or {})
        staging = dict(details.get("staging") or {})
        storage_key = staging.get("storage_key")
        if not storage_key:
            downloaded = PdfDownloadService(self.settings).download(
                paper.external_id,
                candidate,
                doi=paper.doi,
                title=paper.title,
                allow_unknown_license=license_acknowledged,
            )
            storage_key = downloaded.storage_key
            staging = {
                "storage_key": downloaded.storage_key,
                "metadata_key": downloaded.metadata_key,
                "sha256": downloaded.sha256,
                "size_bytes": downloaded.size_bytes,
                "duplicate": downloaded.duplicate,
            }
            task.details = {**details, "stage": "staged", "staging": staging}
            self.db.commit()

        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as output:
                temporary_path = Path(output.name)
            DiscoveryDownloadStorage(self.settings).download_to_path(
                storage_key, temporary_path
            )
            task.details = {**dict(task.details or {}), "stage": "registering"}
            self.db.commit()
            with temporary_path.open("rb") as stream:
                result = ingestion.ingest_pdf_stream(
                    stream,
                    f"{paper.external_id}.pdf",
                    title=paper.title,
                    metadata=metadata,
                    source_provenance=source,
                )
            registered = self.db.get(Paper, result.paper_id)
            if not registered:
                raise RuntimeError("Remote PDF registration did not create a canonical paper.")
            return RemoteImportResult(
                registered, result.status == "duplicate", storage_key
            )
        finally:
            if temporary_path:
                temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _metadata(paper) -> dict:
        return {
            "title": paper.title,
            "authors": paper.authors,
            "year": paper.year,
            "publication_date": paper.publication_date.isoformat()
            if paper.publication_date
            else None,
            "doi": paper.doi,
            "arxiv_id": paper.arxiv_id,
            "pmid": paper.pmid,
            "pmcid": paper.pmcid,
            f"{paper.source}_id": paper.external_id,
            "venue": paper.venue,
            "abstract": paper.abstract,
            "publication_type": paper.publication_type,
            "language": paper.language,
            "license": next(
                (item.license for item in paper.download_candidates if item.license), None
            ),
            "open_access": paper.open_access,
            "source_url": RemoteImportService._clean_url(paper.landing_page_url),
        }

    @staticmethod
    def _clean_url(value: str | None) -> str | None:
        if not value:
            return None
        parsed = urlsplit(value)
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
