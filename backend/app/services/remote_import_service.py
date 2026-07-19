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
from app.services.discovery_service import DiscoveryError, DiscoveryService
from app.services.ingestion_service import IngestionService
from app.services.pdf_download_service import PdfDownloadError, PdfDownloadService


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
        source: str | None = None,
        external_id: str | None = None,
        options: list[dict] | None = None,
        preferred_source: str | None = None,
        license_acknowledged: bool,
    ) -> RemoteImportResult:
        discovery = DiscoveryService(self.settings)
        references = list(options or [])
        if external_id:
            references = [{"source": source or "openalex", "external_id": external_id}]
            preferred_source = source or "openalex"
        if preferred_source:
            references = [item for item in references if item.get("source") == preferred_source]
        if not references:
            raise DiscoveryError("INVALID_IDENTIFIER", "No remote import source was provided.", 400)

        grouped_references: dict[str, list[dict]] = {}
        for reference in references:
            source_name = str(reference.get("source") or "")
            source_references = grouped_references.setdefault(source_name, [])
            external_id = str(reference.get("external_id") or "")
            if not any(str(item.get("external_id") or "") == external_id for item in source_references):
                source_references.append(reference)

        attempts = []
        resolved_sources = []
        last_error = None
        for source_name, source_references in grouped_references.items():
            resolved = []
            source_error = None
            for reference in source_references:
                try:
                    paper = discovery.resolve(
                        source=source_name,
                        external_id=str(reference.get("external_id") or ""),
                    )
                    _, candidate = self._best_candidate(discovery, paper)
                    resolved.append((self._source_rank(candidate, source_name), paper))
                except (DiscoveryError, PdfDownloadError) as exc:
                    source_error = last_error = exc
            if resolved:
                resolved.sort(key=lambda item: item[0])
                resolved_sources.append((resolved[0][0], source_name, resolved, source_error))
                continue
            attempts.append({
                "source": source_name,
                "status": "failed",
                "error_code": source_error.code if source_error else "EXTERNAL_WORK_NOT_FOUND",
            })
            task.details = {**dict(task.details or {}), "source_attempts": attempts}
            self.db.commit()
            if preferred_source and source_error:
                raise source_error

        for _, source_name, resolved, source_error in sorted(
            resolved_sources, key=lambda item: item[0]
        ):
            for _, paper in resolved:
                try:
                    result = self._run_resolved(
                        task, discovery, paper, source_name, license_acknowledged
                    )
                    attempts.append({"source": source_name, "status": "succeeded"})
                    task.details = {
                        **dict(task.details or {}),
                        "source_attempts": attempts,
                        "selected_source": source_name,
                    }
                    self.db.commit()
                    return result
                except (DiscoveryError, PdfDownloadError) as exc:
                    source_error = last_error = exc
            attempts.append({
                "source": source_name,
                "status": "failed",
                "error_code": source_error.code,
            })
            task.details = {**dict(task.details or {}), "source_attempts": attempts}
            self.db.commit()
            if preferred_source:
                raise source_error
        if last_error:
            raise last_error
        raise DiscoveryError("NO_DOWNLOAD_CANDIDATE", "No remote source could be imported.", 404)

    def _run_resolved(
        self,
        task: PaperTask,
        discovery: DiscoveryService,
        paper,
        source: str,
        license_acknowledged: bool,
    ) -> RemoteImportResult:
        metadata = self._metadata(paper)
        ingestion = IngestionService(
            self.db, self.settings.storage_root, self.settings.max_upload_bytes
        )
        existing = ingestion.find_existing(metadata)
        if existing:
            ingestion.merge_existing(existing, metadata, source)
            return RemoteImportResult(existing, True, None)
        self.db.commit()

        details = dict(task.details or {})
        staging = dict(details.get("staging") or {})
        storage_key = (
            staging.get("storage_key")
            if staging.get("source") == source
            and staging.get("external_id") == paper.external_id
            else None
        )
        if not storage_key:
            last_download_error = None
            downloaded = None
            for candidate in discovery.import_candidates(
                paper, license_acknowledged=license_acknowledged
            ):
                try:
                    downloaded = PdfDownloadService(self.settings).download(
                        paper.external_id,
                        candidate,
                        doi=paper.doi,
                        title=paper.title,
                        allow_unknown_license=license_acknowledged,
                    )
                    break
                except PdfDownloadError as exc:
                    last_download_error = exc
            if downloaded is None:
                if last_download_error:
                    raise last_download_error
                raise DiscoveryError(
                    "NO_DOWNLOAD_CANDIDATE", "No remote PDF candidate could be downloaded.", 404
                )
            storage_key = downloaded.storage_key
            staging = {
                "storage_key": downloaded.storage_key,
                "metadata_key": downloaded.metadata_key,
                "sha256": downloaded.sha256,
                "size_bytes": downloaded.size_bytes,
                "duplicate": downloaded.duplicate,
                "source": source,
                "external_id": paper.external_id,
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
    def _best_candidate(discovery: DiscoveryService, paper):
        if not paper.download_candidates:
            return "blocked", None
        candidates = sorted(paper.download_candidates, key=discovery.import_candidate_rank)
        return discovery.license_policy(candidates[0]), candidates[0]

    @staticmethod
    def _source_rank(candidate, source: str) -> tuple:
        return DiscoveryService.source_candidate_rank(candidate, source)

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
