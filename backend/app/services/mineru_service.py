import json
from pathlib import Path
from zipfile import ZipFile

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.ids import new_id
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.schemas.papers import PaperParseResponse
from app.services.artifact_manifest import write_artifact_manifest
from app.services.trace import traced_operation


class MinerUError(Exception):
    pass


class MinerUConfigError(MinerUError):
    pass


class MinerURequestError(MinerUError):
    pass


class MinerUService:
    PROCESSING_STATES = {"waiting-file", "uploading", "pending", "running", "converting"}

    def __init__(
        self,
        db: Session,
        settings: Settings,
        http_client=requests,
    ) -> None:
        self.db = db
        self.settings = settings
        self.http = http_client
        self.parsed_root = Path(settings.storage_root).resolve() / "parsed"

    @traced_operation("parse.mineru.submit")
    def submit_parse(self, paper: Paper, force: bool = False) -> PaperParseResponse:
        token = self._token()
        pdf_path = self._pdf_path(paper)
        task = self._task_for_paper(paper)
        metadata = paper.paper_metadata or {}
        state = metadata.get("mineru_state")
        if state in self.PROCESSING_STATES:
            return self._response(paper, task)
        if state == "done" and not force:
            return self._response(paper, task)
        if task.error_message:
            self._update_metadata(paper, last_parse_error=task.error_message)
        paper.parse_status = "processing"
        self._set_task(task, "parsing", "mineru_upload_url_requested", 0.05)
        self.db.commit()

        payload = {
            "files": [{"name": pdf_path.name, "data_id": paper.paper_id}],
            "model_version": self.settings.mineru_model_version,
            "language": self.settings.mineru_language,
            "enable_table": self.settings.mineru_enable_table,
            "enable_formula": self.settings.mineru_enable_formula,
            "is_ocr": self.settings.mineru_is_ocr,
        }

        try:
            body = self._json_response(
                self.http.post(
                    f"{self._base_url()}/api/v4/file-urls/batch",
                    headers=self._headers(token),
                    json=payload,
                    timeout=30,
                )
            )
            batch_id = body["data"]["batch_id"]
            upload_url = body["data"]["file_urls"][0]
            self._update_metadata(
                paper,
                mineru_batch_id=batch_id,
                mineru_state="waiting-file",
            )
            self._set_task(task, "parsing", "mineru_upload_url_requested", 0.1)
            self.db.commit()

            with pdf_path.open("rb") as pdf:
                upload_response = self.http.put(upload_url, data=pdf, timeout=180)
            if upload_response.status_code not in {200, 201, 204}:
                raise MinerURequestError(f"MinerU upload failed: {upload_response.status_code}")

            self._update_metadata(paper, mineru_state="pending")
            self._set_task(task, "parsing", "mineru_submitted", 0.2)
            self.db.commit()
        except Exception as exc:
            self._fail(task, paper, str(exc))
            if isinstance(exc, MinerUError):
                raise
            raise MinerURequestError(str(exc)) from exc

        return self._response(paper, task)

    @traced_operation("parse.mineru.poll")
    def poll_parse(self, paper: Paper) -> PaperParseResponse:
        token = self._token()
        metadata = paper.paper_metadata or {}
        batch_id = metadata.get("mineru_batch_id")
        if not batch_id:
            raise ValueError("Paper has not been submitted to MinerU.")

        task = self._task_for_paper(paper)
        body = self._json_response(
            self.http.get(
                f"{self._base_url()}/api/v4/extract-results/batch/{batch_id}",
                headers=self._headers(token),
                timeout=30,
            )
        )
        result = self._extract_result(body)
        state = result.get("state")
        self._write_result_json(paper.paper_id, body)

        if state in self.PROCESSING_STATES:
            progress = self._progress(result)
            self._update_metadata(paper, mineru_state=state)
            self._set_task(task, "parsing", "mineru_running", progress)
            self.db.commit()
            return self._response(paper, task)

        if state == "failed":
            message = result.get("err_msg") or "MinerU parsing failed."
            self._fail(task, paper, message, mineru_state="failed")
            return self._response(paper, task)

        if state != "done":
            raise MinerURequestError(f"Unexpected MinerU state: {state}")

        full_zip_url = result.get("full_zip_url")
        if not full_zip_url:
            raise MinerURequestError("MinerU result is done but full_zip_url is missing.")

        parsed_dir = self._download_and_extract(paper.paper_id, full_zip_url)
        manifest_path = self._write_manifest(paper, parsed_dir)
        has_content_list = self._content_list_path(parsed_dir) is not None
        self._update_metadata(
            paper,
            mineru_state="done",
            mineru_full_zip_url=full_zip_url,
            parsed_dir=str(parsed_dir),
            artifact_manifest_path=str(manifest_path),
            parse_quality=self._parse_quality(
                paper,
                parsed_dir,
                status="good" if has_content_list else "suspicious",
                structure_quality="partial",
                fallback_reason=None if has_content_list else "content_list_missing",
            ),
        )
        paper.parse_status = "ready"
        paper.storage_status = "parsed_fulltext"
        paper.paper_quality = "good" if has_content_list else "suspicious"
        self._set_task(task, "parsed", "mineru_done", 1.0)
        self.db.commit()
        return self._response(paper, task)

    def _token(self) -> str:
        if not self.settings.mineru_api_token:
            raise MinerUConfigError("MINERU_API_TOKEN is not configured.")
        return self.settings.mineru_api_token

    def _base_url(self) -> str:
        return self.settings.mineru_base_url.rstrip("/")

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _pdf_path(self, paper: Paper) -> Path:
        if not paper.pdf_path:
            raise ValueError("Paper has no local PDF path.")
        pdf_path = Path(paper.pdf_path)
        if not pdf_path.exists():
            raise ValueError("Paper PDF file does not exist.")
        return pdf_path

    def _task_for_paper(self, paper: Paper) -> IngestionTask:
        task = self.db.scalar(
            select(IngestionTask)
            .where(IngestionTask.paper_id == paper.paper_id)
            .order_by(IngestionTask.created_at.desc())
            .limit(1)
        )
        if task is not None:
            return task

        task = IngestionTask(task_id=new_id("task"), paper_id=paper.paper_id)
        self.db.add(task)
        return task

    def _json_response(self, response) -> dict:
        response.raise_for_status()
        body = response.json()
        if body.get("code") != 0:
            raise MinerURequestError(body.get("msg") or "MinerU request failed.")
        return body

    def _extract_result(self, body: dict) -> dict:
        results = body.get("data", {}).get("extract_result", [])
        if not results:
            raise MinerURequestError("MinerU batch result is empty.")
        return results[0]

    def _progress(self, result: dict) -> float:
        progress = result.get("extract_progress") or {}
        total = progress.get("total_pages") or 0
        extracted = progress.get("extracted_pages") or 0
        if total <= 0:
            return 0.3
        return min(0.9, 0.2 + 0.7 * extracted / total)

    def _download_and_extract(self, paper_id: str, full_zip_url: str) -> Path:
        parsed_dir = self.parsed_root / paper_id
        parsed_dir.mkdir(parents=True, exist_ok=True)
        zip_path = parsed_dir / "mineru_result.zip"
        response = self.http.get(full_zip_url, timeout=180)
        response.raise_for_status()
        zip_path.write_bytes(response.content)

        with ZipFile(zip_path) as archive:
            root = parsed_dir.resolve()
            for member in archive.infolist():
                target = (parsed_dir / member.filename).resolve()
                if not target.is_relative_to(root):
                    raise MinerURequestError("Unsafe path found in MinerU zip.")
            archive.extractall(parsed_dir)
        return parsed_dir

    def _write_result_json(self, paper_id: str, body: dict) -> None:
        parsed_dir = self.parsed_root / paper_id
        parsed_dir.mkdir(parents=True, exist_ok=True)
        (parsed_dir / "mineru_result.json").write_text(
            json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _write_manifest(self, paper: Paper, parsed_dir: Path) -> Path:
        return write_artifact_manifest(
            parsed_dir,
            paper.paper_id,
            paper.pdf_sha256 or (paper.paper_metadata or {}).get("pdf_sha256"),
            {
                "mineru": {
                    "enabled": True,
                    "version": self.settings.mineru_model_version,
                    "language": self.settings.mineru_language,
                    "enable_table": self.settings.mineru_enable_table,
                    "enable_formula": self.settings.mineru_enable_formula,
                    "is_ocr": self.settings.mineru_is_ocr,
                },
                "grobid": {
                    "enabled": bool(getattr(self.settings, "enable_grobid", False)),
                    "version": None,
                },
            },
        )

    def _content_list_path(self, parsed_dir: Path) -> Path | None:
        for pattern in (
            "*content_list_v2.json",
            "content_list_v2.json",
            "*content_list.json",
            "content_list.json",
        ):
            matches = sorted(parsed_dir.rglob(pattern))
            if matches:
                return matches[0]
        return None

    def _parse_quality(
        self,
        paper: Paper,
        parsed_dir: Path | None = None,
        status: str = "failed",
        structure_quality: str = "failed",
        fallback_reason: str | None = None,
    ) -> dict:
        previous = dict((paper.paper_metadata or {}).get("parse_quality") or {})
        asset_count = previous.get("asset_count")
        if parsed_dir is not None:
            image_dir = parsed_dir / "images"
            asset_count = (
                sum(1 for item in image_dir.rglob("*") if item.is_file())
                if image_dir.exists()
                else 0
            )
        previous.update(
            {
                "status": status,
                "pages": previous.get("pages"),
                "evidence_count": previous.get("evidence_count", 0),
                "asset_count": asset_count or 0,
                "ocr_enabled": self.settings.mineru_is_ocr,
                "fallback_reason": fallback_reason,
                "structure_quality": structure_quality,
                "parser_versions": {
                    "mineru": self.settings.mineru_model_version,
                    "grobid": None,
                },
            }
        )
        return previous

    def _update_metadata(self, paper: Paper, **values) -> None:
        metadata = dict(paper.paper_metadata or {})
        metadata.update(values)
        paper.paper_metadata = metadata

    def _set_task(
        self, task: IngestionTask, status: str, stage: str, progress: float
    ) -> None:
        task.status = status
        task.stage = stage
        task.progress = progress
        task.error_message = None

    def _fail(
        self,
        task: IngestionTask,
        paper: Paper,
        message: str,
        mineru_state: str = "failed",
    ) -> None:
        self._update_metadata(paper, mineru_state=mineru_state)
        paper.parse_status = "failed"
        paper.paper_quality = "failed"
        self._update_metadata(
            paper,
            parse_quality=self._parse_quality(
                paper, status="failed", structure_quality="failed", fallback_reason=message
            ),
            last_parse_error=message,
        )
        task.status = "failed"
        task.stage = "mineru_failed"
        task.progress = task.progress or 0.0
        task.error_message = message
        self.db.commit()

    def _response(self, paper: Paper, task: IngestionTask) -> PaperParseResponse:
        metadata = paper.paper_metadata or {}
        return PaperParseResponse(
            paper_id=paper.paper_id,
            task_id=task.task_id,
            status=task.status,
            stage=task.stage,
            mineru_batch_id=metadata.get("mineru_batch_id"),
            mineru_state=metadata.get("mineru_state"),
            parsed_dir=metadata.get("parsed_dir"),
            error_message=task.error_message,
        )
