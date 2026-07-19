from __future__ import annotations

import json
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.ids import new_id
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.services.ingestion_service import IngestionService
from app.services.pipeline_batch_service import PipelineBatchService
from app.services.pipeline_service import reconcile_import_batch
from app.services.task_queue import (
    dispatch_batch_window,
    enqueue_submitted_process,
)


class BatchImportService:
    """Import a staged directory; object storage prefixes can be mounted as a directory."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self.db, self.settings = db, settings

    def create_remote_batch(self, items: list[dict]) -> ImportBatch:
        first_source = (
            items[0].get("preferred_source") or items[0].get("source") or "auto"
            if items else "auto"
        )
        if self.settings.pipeline_v2_enabled:
            service = PipelineBatchService(self.db)
            batch = service.create_remote_batch(
                source=f"remote:{first_source}" if items else "remote"
            )
            service.append_remote_items(batch, items)
            batch.intake_closed = True
            batch.expansion_status = "completed"
            reconcile_import_batch(self.db, batch.batch_id)
            self.db.commit()
            return batch

        batch = ImportBatch(
            batch_id=new_id("batch"),
            source=f"remote:{first_source}" if items else "remote",
            status="processing",
            total_items=len(items),
            details={"kind": "remote_import"},
        )
        self.db.add(batch)
        seen = set()
        for value in items:
            source_key = json.dumps(value, sort_keys=True, ensure_ascii=False)
            if source_key in seen:
                continue
            seen.add(source_key)
            self.db.add(
                ImportBatchItem(
                    item_id=new_id("batchitem"),
                    batch_id=batch.batch_id,
                    source_key=source_key,
                    status="pending",
                    metadata_payload=value,
                    details={"stage": "queued"},
                )
            )
        batch.total_items = len(seen)
        self.db.commit()
        task_ids = dispatch_batch_window(self.db, batch.batch_id)
        self.db.commit()
        for task_id in task_ids:
            task = self.db.get(PaperTask, task_id)
            if task:
                enqueue_submitted_process(self.db, task)
        return batch

    def import_directory(self, source: str, manifest_path: str | None = None) -> ImportBatch:
        if "://" in source:
            raise ValueError("Remote URIs are not configured. Use a local or mounted directory.")
        root = Path(source).resolve()
        if not root.is_dir():
            raise ValueError("Batch source must be a readable directory.")
        manifest = self._manifest(Path(manifest_path).resolve()) if manifest_path else {}
        files = sorted(path for path in root.rglob("*.pdf") if path.is_file())
        batch = ImportBatch(batch_id=new_id("batch"), source=str(root), status="processing", total_items=len(files), details={"manifest": str(manifest_path) if manifest_path else None})
        self.db.add(batch)
        self.db.commit()
        for path in files:
            key = path.relative_to(root).as_posix()
            item = ImportBatchItem(item_id=new_id("batchitem"), batch_id=batch.batch_id, source_key=key, status="running", metadata_payload=manifest.get(key) or {})
            self.db.add(item)
            self.db.commit()
            try:
                metadata = item.metadata_payload or {}
                with path.open("rb") as stream:
                    response = IngestionService(
                        self.db, self.settings.storage_root, self.settings.max_upload_bytes
                    ).ingest_uploaded_pdf(
                        UploadFile(stream, filename=path.name),
                        title=metadata.get("title"),
                        metadata=metadata,
                        source_provenance="batch_import",
                    )
                paper = self.db.get(Paper, response.paper_id)
                item.paper_id = response.paper_id
                if paper and paper.evidence_status == "ready" and paper.embedding_status == "ready":
                    item.status = "succeeded"
                    batch.completed_items += 1
                else:
                    item.status = "pending"
                self.db.commit()
            except Exception as exc:
                item.status, item.error_message = "failed", str(exc)
                batch.failed_items += 1
                self.db.commit()
        task_ids = dispatch_batch_window(self.db, batch.batch_id)
        self._refresh_batch(batch)
        self.db.commit()
        for task_id in task_ids:
            task = self.db.get(PaperTask, task_id)
            if task:
                enqueue_submitted_process(self.db, task)
        return batch

    def retry_failed(self, batch: ImportBatch) -> int:
        items = self.db.scalars(
            select(ImportBatchItem).where(
                ImportBatchItem.batch_id == batch.batch_id,
                ImportBatchItem.status == "failed",
            )
        ).all()
        for item in items:
            item.status, item.error_message = "pending", None
            item.details = {**dict(item.details or {}), "stage": "queued"}
        batch.failed_items = max(0, batch.failed_items - len(items))
        batch.status = "processing"
        task_ids = dispatch_batch_window(self.db, batch.batch_id)
        self.db.commit()
        for task_id in task_ids:
            task = self.db.get(PaperTask, task_id)
            if task:
                enqueue_submitted_process(self.db, task)
        return len(items)

    def _refresh_batch(self, batch: ImportBatch) -> None:
        pending = self.db.scalar(select(ImportBatchItem.item_id).where(ImportBatchItem.batch_id == batch.batch_id, ImportBatchItem.status.in_(("pending", "queued", "running", "retrying"))).limit(1))
        if not pending:
            batch.status = (
                "partial_failed"
                if batch.failed_items and batch.completed_items
                else "failed"
                if batch.failed_items
                else "succeeded"
            )

    def _manifest(self, path: Path) -> dict[str, dict]:
        if not path.is_file():
            raise ValueError("Manifest must be a readable JSONL file.")
        values = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            value = json.loads(line)
            key = value.pop("path", None)
            if not isinstance(key, str) or not key:
                raise ValueError("Every manifest row requires a path.")
            values[key.replace("\\", "/")] = value
        return values
