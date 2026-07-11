from hashlib import sha256
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.models.resource_asset import ResourceAsset
from app.schemas.papers import PaperIngestResponse


class IngestionService:
    """Store a PDF and register only current v1 models."""

    def __init__(self, db: Session, storage_root: str, max_upload_bytes: int = 50 * 1024 * 1024) -> None:
        self.db, self.root, self.max_upload_bytes = db, Path(storage_root).resolve(), max_upload_bytes

    def ingest_uploaded_pdf(self, file: UploadFile, title: str | None = None) -> PaperIngestResponse:
        if not file.filename or not file.filename.lower().endswith(".pdf"):
            raise ValueError("Uploaded file must have a .pdf filename.")
        paper_id, task_id = new_id("paper"), new_id("task")
        key = f"pdfs/{paper_id}.pdf"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        digest, size = sha256(), 0
        try:
            with path.open("wb") as output:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > self.max_upload_bytes:
                        raise ValueError(f"Uploaded PDF exceeds the {self.max_upload_bytes} byte limit.")
                    digest.update(chunk)
                    output.write(chunk)
            if not size:
                raise ValueError("Uploaded PDF file is empty.")
            pdf_hash = digest.hexdigest()
            existing = self.db.scalar(select(Paper).where(Paper.pdf_sha256 == pdf_hash).limit(1))
            if existing:
                path.unlink(missing_ok=True)
                task = PaperTask(task_id=task_id, paper_id=existing.paper_id, operation="ingest", provider="local", status="succeeded", progress=1.0, details={"result": {"duplicate": True, "original_filename": file.filename}})
                self.db.add(task)
                self.db.commit()
                return PaperIngestResponse(paper_id=existing.paper_id, task_id=task_id, status="duplicate")
            paper = Paper(paper_id=paper_id, title=title or file.filename, source_provenance="user_upload", pdf_storage_key=key, pdf_sha256=pdf_hash, parse_status="not_started", evidence_status="not_started", embedding_status="not_started", multimodal_status="not_started")
            asset = ResourceAsset(asset_id=new_id("asset"), paper_id=paper_id, evidence_id=None, asset_type="pdf", variant="original", mime_type="application/pdf", storage_key=key, sha256=pdf_hash, size_bytes=size, caption=None, location=None, created_from="upload")
            task = PaperTask(task_id=task_id, paper_id=paper_id, operation="ingest", provider="local", status="succeeded", progress=1.0, details={"result": {"original_filename": file.filename, "storage_key": key}})
            self.db.add_all([paper, asset, task])
            self.db.commit()
            return PaperIngestResponse(paper_id=paper_id, task_id=task_id, status="succeeded")
        except Exception:
            self.db.rollback()
            path.unlink(missing_ok=True)
            raise
