from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.schemas.papers import PaperIngestResponse


class IngestionService:
    def __init__(
        self, db: Session, storage_root: str, max_upload_bytes: int = 50 * 1024 * 1024
    ) -> None:
        self.db = db
        self.pdf_dir = Path(storage_root).resolve() / "pdfs"
        self.max_upload_bytes = max_upload_bytes

    def ingest_uploaded_pdf(
        self, file: UploadFile, title: str | None = None
    ) -> PaperIngestResponse:
        if not file.filename or not file.filename.lower().endswith(".pdf"):
            raise ValueError("Uploaded PDF file must have a .pdf filename.")
        allowed_content_types = {
            None,
            "",
            "application/pdf",
            "application/x-pdf",
            "application/octet-stream",
        }
        if file.content_type not in allowed_content_types:
            raise ValueError("Only PDF uploads are supported.")

        paper_id = new_id("paper")
        task_id = new_id("task")
        self.pdf_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = self.pdf_dir / f"{paper_id}.pdf"

        try:
            with pdf_path.open("wb") as output:
                total = 0
                header = b""
                while chunk := file.file.read(1024 * 1024):
                    if not header:
                        header = chunk[:5]
                        if not header.startswith(b"%PDF-"):
                            raise ValueError("Uploaded file content is not a valid PDF.")
                    total += len(chunk)
                    if total > self.max_upload_bytes:
                        raise ValueError(
                            f"Uploaded PDF exceeds the {self.max_upload_bytes} byte limit."
                        )
                    output.write(chunk)
                if not header:
                    raise ValueError("Uploaded PDF file is empty.")

            paper = Paper(
                paper_id=paper_id,
                title=title,
                source_type="upload",
                pdf_path=str(pdf_path),
                paper_metadata={"original_filename": file.filename},
            )
            task = IngestionTask(
                task_id=task_id,
                paper_id=paper_id,
                status="saved",
                stage="file_saved",
                progress=1.0,
            )
            self.db.add(paper)
            self.db.add(task)
            self.db.commit()
        except Exception:
            self.db.rollback()
            pdf_path.unlink(missing_ok=True)
            raise

        return PaperIngestResponse(paper_id=paper_id, task_id=task_id, status="saved")
