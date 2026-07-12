from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import redis
from rq import Queue, Repeat, Retry, get_current_job
from rq.job import Job
from rq.registry import ScheduledJobRegistry, StartedJobRegistry
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.ids import new_id
from app.db.session import SessionLocal
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.operational_control import ExecutionAttempt
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.models.workflow_run import WorkflowRun
from app.schemas.v1 import CitationGroundRequest, EvidencePackRequest
from app.services.embedding_index_service import EmbeddingIndexService
from app.services.enrichment_service import EnrichmentService
from app.services.evidence_builder import EvidenceBuilderService
from app.services.metadata_enrichment_service import MetadataEnrichmentService
from app.services.mineru_service import MinerUService
from app.services.paper_search_service import PaperSearchIndexService
from app.services.provider_control_service import aggregate_provider_metrics
from app.services.workflow_service import CitationGroundingWorkflow, EvidencePackWorkflow

RQ_RETRY_INTERVALS = [120, 600, 1800]
INTERACTIVE_QUEUE = "literature-interactive"
INGEST_QUEUE = "literature-ingest"
MAINTENANCE_QUEUE = "literature-maintenance"
QUEUE_NAMES = [INTERACTIVE_QUEUE, INGEST_QUEUE, MAINTENANCE_QUEUE]
PROCESS_OPERATION = "process"
ACTIVE_PROCESS_STATUSES = ("queued", "running", "retrying")


def submit_process_task(
    db,
    paper_id: str,
    *,
    provider: str = "local",
    options: dict | None = None,
    details: dict | None = None,
) -> tuple[PaperTask, bool]:
    """Create one complete processing task, or return the paper's active task."""
    paper = db.scalar(select(Paper).where(Paper.paper_id == paper_id).with_for_update())
    if not paper:
        raise ValueError("Paper not found.")
    active = db.scalar(
        select(PaperTask)
        .where(
            PaperTask.paper_id == paper_id,
            PaperTask.operation == PROCESS_OPERATION,
            PaperTask.status.in_(ACTIVE_PROCESS_STATUSES),
        )
        .order_by(PaperTask.created_at.desc())
        .limit(1)
    )
    if active:
        return active, False

    task = PaperTask(
        task_id=new_id("task"),
        paper_id=paper_id,
        operation=PROCESS_OPERATION,
        provider=provider,
        status="queued",
        progress=0.0,
        details={
            **(details or {}),
            "options": options or {},
            "stage": "queued",
            "queue": {"attempt": 0, "max_attempts": 4},
        },
    )
    paper.parse_status = "queued"
    paper.evidence_status = "not_started"
    paper.multimodal_status = "not_started"
    paper.embedding_status = "not_started"
    db.add(task)
    return task, True


def enqueue_submitted_process(db, task: PaperTask) -> PaperTask:
    """Persist a process task and attach its RQ job without hiding enqueue failures."""
    db.commit()
    try:
        job_id = enqueue_task(task.task_id)
        task.details = {
            **dict(task.details or {}),
            "queue": {**dict((task.details or {}).get("queue") or {}), "job_id": job_id},
        }
        db.commit()
    except Exception as exc:
        paper = db.get(Paper, task.paper_id)
        task.status = "failed"
        task.finished_at = datetime.now(UTC)
        task.error_message = f"Task queue unavailable: {exc}"
        task.details = {
            **dict(task.details or {}),
            "stage": "failed",
            "queue": {
                **dict((task.details or {}).get("queue") or {}),
                "error_code": "QUEUE_UNAVAILABLE",
                "last_error": str(exc),
            },
        }
        if paper:
            paper.parse_status = "failed"
        db.commit()
    return task


def enqueue_task(task_id: str, job_id: str | None = None) -> str:
    settings = get_settings()
    db = SessionLocal()
    try:
        task = db.get(PaperTask, task_id)
        queue_name = (
            MAINTENANCE_QUEUE
            if task and task.operation in {"index", "repair_representations"}
            else INGEST_QUEUE
        )
    finally:
        db.close()
    connection = redis.Redis.from_url(settings.redis_url)
    if connection.get(f"admin:queue:paused:{queue_name}"):
        queue_name = f"{queue_name}-paused"
    queue = Queue(queue_name, connection=connection)
    job = queue.enqueue(
        execute_task,
        task_id,
        job_id=job_id or task_id,
        retry=Retry(max=3, interval=RQ_RETRY_INTERVALS),
    )
    return job.id


def enqueue_workflow(run_id: str) -> str:
    settings = get_settings()
    connection = redis.Redis.from_url(settings.redis_url)
    queue_name = (
        f"{INTERACTIVE_QUEUE}-paused"
        if connection.get(f"admin:queue:paused:{INTERACTIVE_QUEUE}")
        else INTERACTIVE_QUEUE
    )
    queue = Queue(queue_name, connection=connection)
    job = queue.enqueue(
        execute_workflow,
        run_id,
        job_id=run_id,
        job_timeout=settings.workflow_job_timeout_seconds,
        retry=Retry(max=3, interval=RQ_RETRY_INTERVALS),
    )
    return job.id


def execute_workflow(run_id: str) -> None:
    db = SessionLocal()
    try:
        run = db.get(WorkflowRun, run_id)
        if not run or run.status == "succeeded":
            return
        details = dict(run.details or {})
        queue_details = dict(details.get("queue") or {})
        queue_details["attempt"] = int(queue_details.get("attempt", 0)) + 1
        job = get_current_job()
        queue_details["max_attempts"] = queue_details["attempt"] + int(
            getattr(job, "retries_left", 0) or 0
        )
        queue_details.pop("next_retry_at", None)
        queue_details.pop("last_error", None)
        queue_details.pop("error_code", None)
        details["queue"] = queue_details
        details["stage"] = (
            "claim_extraction" if run.workflow == "citation_grounding" else "retrieval_and_judging"
        )
        run.details, run.status, run.progress, run.started_at, run.error_message = (
            details,
            "running",
            0.1,
            datetime.now(UTC),
            None,
        )
        db.commit()
        attempt_row = _start_attempt(
            db, "workflow", run_id, queue_details["attempt"], details["stage"], run.workflow
        )

        def update_stage(stage: str, progress: float) -> None:
            current = db.get(WorkflowRun, run_id)
            if current:
                current.progress = progress
                current.details = {**dict(current.details or {}), "stage": stage}
                db.commit()

        payload = run.request_payload
        if run.workflow == "evidence_pack":
            body = EvidencePackRequest.model_validate(payload)
            result = EvidencePackWorkflow(db, get_settings()).build(
                body.claims, body.scope, body.filters, body.top_k_per_claim, update_stage
            )
        elif run.workflow == "citation_grounding":
            body = CitationGroundRequest.model_validate(payload)
            result = CitationGroundingWorkflow(db, get_settings()).ground(
                body.draft, body.scope, body.filters, body.top_k_per_claim, update_stage
            )
        else:
            raise RuntimeError(f"Unsupported workflow: {run.workflow}")
        run.result_payload, run.status, run.progress, run.finished_at = (
            result,
            "succeeded",
            1.0,
            datetime.now(UTC),
        )
        run.details = {**dict(run.details or {}), "stage": "succeeded"}
        _finish_attempt(attempt_row, "succeeded", "succeeded")
        db.commit()
    except Exception as exc:
        db.rollback()
        run = db.get(WorkflowRun, run_id)
        job = get_current_job()
        will_retry = bool(job and job.retries_left and _is_retryable(exc))
        if run:
            details = dict(run.details or {})
            queue_details = dict(details.get("queue") or {})
            queue_details.update(_retry_details(queue_details, exc, job, run.workflow))
            details["queue"] = queue_details
            details["stage"] = "retrying" if will_retry else "failed"
            run.details, run.error_message = details, str(exc)
            if will_retry:
                run.status, run.progress, run.finished_at = "queued", 0.0, None
            else:
                run.status, run.finished_at = "failed", datetime.now(UTC)
            _fail_attempt(
                db,
                "workflow",
                run_id,
                queue_details.get("attempt", 1),
                exc,
                will_retry,
                queue_details.get("next_retry_at"),
            )
            db.commit()
        if will_retry:
            raise
    finally:
        db.close()


def execute_task(task_id: str) -> None:
    """RQ entry point. Each job owns a fresh session and one exact task."""
    db = SessionLocal()
    try:
        task = db.get(PaperTask, task_id)
        if not task or task.status in {"succeeded", "stale", "cancelled"}:
            return
        if task.operation != PROCESS_OPERATION:
            task.status = "stale"
            task.finished_at = datetime.now(UTC)
            task.details = {**dict(task.details or {}), "stage": "superseded"}
            db.commit()
            return
        paper = db.get(Paper, task.paper_id)
        if not paper:
            raise RuntimeError("Task paper no longer exists.")
        task.status, task.started_at, task.error_message = "running", datetime.now(UTC), None
        details = dict(task.details or {})
        queue_details = dict(details.get("queue") or {})
        queue_details["attempt"] = int(queue_details.get("attempt", 0)) + 1
        job = get_current_job()
        queue_details["max_attempts"] = queue_details["attempt"] + int(
            getattr(job, "retries_left", 0) or 0
        )
        queue_details.pop("next_retry_at", None)
        queue_details.pop("last_error", None)
        queue_details.pop("error_code", None)
        details["queue"] = queue_details
        details["stage"] = "parsing"
        task.details = details
        paper.parse_status = "running"
        _mark_batch_item(db, task, "running")
        db.commit()
        attempt_row = _start_attempt(
            db, "task", task_id, queue_details["attempt"], details["stage"], task.provider
        )

        options = details.get("options") or {}
        force_rebuild = bool(options.get("force"))
        reuse_parse = bool(options.get("reuse_parse"))
        _task_stage(db, task, attempt_row, "parsing", 0.05)
        MinerUService(db, get_settings()).run_task(
            paper, task, force=force_rebuild and not reuse_parse
        )
        try:
            metadata_result = MetadataEnrichmentService().enrich(
                paper,
                (Path(get_settings().storage_root).resolve() / "parsed" / paper.paper_id).resolve(),
            )
            task.details = {**dict(task.details or {}), "metadata": metadata_result}
            db.commit()
        except Exception as metadata_error:
            task.details = {
                **dict(task.details or {}),
                "metadata": {"status": "unavailable", "error_type": type(metadata_error).__name__},
            }
            db.commit()
        _check_cancel(task)
        _task_stage(db, task, attempt_row, "evidence", 0.35)
        EvidenceBuilderService(db, get_settings()).build_for_paper(
            paper, task, force=force_rebuild, full_rebuild=bool(options.get("full_rebuild"))
        )
        _check_cancel(task)
        _task_stage(db, task, attempt_row, "multimodal", 0.46)
        EnrichmentService(db, get_settings()).enrich_paper(paper, task=task, force=force_rebuild)
        _check_cancel(task)
        _task_stage(db, task, attempt_row, "embedding", 0.55)
        result = EmbeddingIndexService(db, get_settings()).build_for_paper(
            paper, force_rebuild=force_rebuild
        )
        _task_stage(db, task, attempt_row, "indexing", 0.9)
        PaperSearchIndexService(db, get_settings()).build_for_paper(paper, include_embedding=True)
        task.details = {
            **dict(task.details or {}),
            "result": {"embedded": result.embedded_count, "skipped": result.skipped_count},
        }

        task.status, task.progress, task.finished_at = "succeeded", 1.0, datetime.now(UTC)
        task.error_message = None
        queue_details = {
            key: value
            for key, value in dict((task.details or {}).get("queue") or {}).items()
            if key not in {"last_error", "error_code", "next_retry_at"}
        }
        task.details = {**dict(task.details or {}), "stage": "succeeded", "queue": queue_details}
        _finish_attempt(attempt_row, "succeeded", "succeeded")
        next_tasks = _finish_batch_item(db, task, "succeeded")
        db.commit()
        for next_task_id in next_tasks:
            enqueue_task(next_task_id)
    except Exception as exc:
        db.rollback()
        task = db.get(PaperTask, task_id)
        will_retry = False
        if task:
            job = get_current_job()
            will_retry = bool(job and job.retries_left and _is_retryable(exc))
            details = dict(task.details or {})
            queue_details = dict(details.get("queue") or {})
            failed_stage = str(details.get("stage") or "processing")
            details["queue"] = _retry_details(queue_details, exc, job, task.provider)
            details["failed_stage"] = failed_stage
            details["stage"] = "retrying" if will_retry else "failed"
            task.details, task.error_message = details, str(exc)
            if will_retry:
                task.status, task.progress, task.finished_at = "queued", 0.0, None
                _mark_batch_item(db, task, "retrying", str(exc))
            else:
                cancelled = details["queue"].get("error_code") == "TASK_CANCELLED"
                task.status, task.finished_at = (
                    "cancelled" if cancelled else "failed",
                    datetime.now(UTC),
                )
                details["stage"] = "cancelled" if cancelled else "failed"
                task.details = details
                paper = db.get(Paper, task.paper_id)
                if paper and task.operation == PROCESS_OPERATION:
                    stage = str((task.details or {}).get("failed_stage") or "")
                    if cancelled:
                        paper.parse_status = "cancelled"
                    elif stage in {"parsing", "retrying"}:
                        paper.parse_status = "failed"
                    elif stage == "evidence":
                        paper.evidence_status = "failed"
                    elif stage == "multimodal":
                        paper.multimodal_status = "failed"
                    elif stage in {"embedding", "indexing"}:
                        paper.embedding_status = "failed"
                _finish_batch_item(db, task, "failed", str(exc))
            _fail_attempt(
                db,
                "task",
                task_id,
                queue_details.get("attempt", 1),
                exc,
                will_retry,
                details["queue"].get("next_retry_at"),
            )
            db.commit()
        if will_retry:
            raise
    finally:
        db.close()


def _finish_batch_item(
    db, task: PaperTask, status: str, error_message: str | None = None
) -> list[str]:
    item_id = (task.details or {}).get("batch_item_id")
    if not item_id:
        return []
    item = db.get(ImportBatchItem, item_id)
    if not item or item.status == status:
        return []
    batch = db.get(ImportBatch, item.batch_id)
    item.status, item.error_message = status, error_message
    if batch:
        if status == "succeeded":
            batch.completed_items += 1
        elif status == "failed":
            batch.failed_items += 1
        pending = db.scalar(
            select(ImportBatchItem.item_id)
            .where(
                ImportBatchItem.batch_id == batch.batch_id,
                ImportBatchItem.status.in_(
                    ("pending", "ingesting", "queued", "running", "retrying")
                ),
            )
            .limit(1)
        )
        if not pending:
            batch.status = "failed" if batch.failed_items else "succeeded"
        return dispatch_batch_window(db, batch.batch_id)
    return []


def _retry_details(details: dict, exc: Exception, job, provider: str | None) -> dict:
    retries_left = int(getattr(job, "retries_left", 0) or 0)
    retry_index = max(0, len(RQ_RETRY_INTERVALS) - retries_left)
    result = {
        **details,
        "last_error": str(exc),
        "error_code": _error_code(exc),
        "provider": getattr(exc, "provider", None) or provider,
        "credential_id": getattr(exc, "credential_id", None),
        "max_attempts": max(
            int(details.get("max_attempts", 0) or 0),
            int(details.get("attempt", 0) or 0) + retries_left,
        ),
    }
    if retries_left:
        delay = RQ_RETRY_INTERVALS[min(retry_index, len(RQ_RETRY_INTERVALS) - 1)]
        result["next_retry_at"] = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
    else:
        result.pop("next_retry_at", None)
    return result


def _error_code(exc: Exception) -> str:
    if getattr(exc, "error_code", None):
        return exc.error_code
    value = str(exc).lower()
    error_type = type(exc).__name__.lower()
    if "429" in value or "rate limit" in value:
        return "PROVIDER_RATE_LIMITED"
    if "timeout" in value or "timeout" in error_type:
        return "PROVIDER_TIMEOUT"
    if "http 5" in value or "connection" in value or "connection" in error_type:
        return "PROVIDER_UNAVAILABLE"
    if "not found" in value or "no longer exists" in value or "missing" in value:
        return "RESOURCE_NOT_FOUND"
    if "unsupported" in value or "invalid" in value or "format" in value:
        return "INVALID_INPUT"
    if "foreignkeyviolation" in error_type or "foreign key constraint" in value:
        return "DATA_INTEGRITY_BLOCKED"
    return "TASK_EXECUTION_FAILED"


def _is_retryable(exc: Exception) -> bool:
    if hasattr(exc, "retryable"):
        return bool(exc.retryable)
    value = str(exc).lower()
    if "http 4" in value and "429" not in value:
        return False
    if any(
        marker in value
        for marker in ("timeout", "timed out", "connection", "http 429", "http 5", "rate limit")
    ):
        return True
    # Provider clients do not always preserve HTTP details, but their transient class name does.
    return type(exc).__name__ in {"ConnectionError", "Timeout", "ReadTimeout", "ConnectTimeout"}


def _start_attempt(
    db, owner_type: str, owner_id: str, attempt: int, stage: str, provider: str | None
):
    row = ExecutionAttempt(
        attempt_id=new_id("attempt"),
        owner_type=owner_type,
        owner_id=owner_id,
        attempt=attempt,
        stage=stage,
        status="running",
        provider=provider,
    )
    db.add(row)
    db.commit()
    return row


def _finish_attempt(row: ExecutionAttempt, status: str, stage: str) -> None:
    row.status, row.stage, row.finished_at = status, stage, datetime.now(UTC)


def _fail_attempt(
    db,
    owner_type: str,
    owner_id: str,
    attempt: int,
    exc: Exception,
    retrying: bool,
    next_retry_at: str | None,
) -> None:
    row = db.scalar(
        select(ExecutionAttempt).where(
            ExecutionAttempt.owner_type == owner_type,
            ExecutionAttempt.owner_id == owner_id,
            ExecutionAttempt.attempt == attempt,
        )
    )
    if row:
        row.status = "retrying" if retrying else "failed"
        row.stage = "retrying" if retrying else "failed"
        row.error_code = _error_code(exc)
        row.error_message = str(exc)
        row.next_retry_at = datetime.fromisoformat(next_retry_at) if next_retry_at else None
        row.finished_at = datetime.now(UTC)


def _task_stage(
    db, task: PaperTask, attempt: ExecutionAttempt, stage: str, progress: float
) -> None:
    task.progress = progress
    task.details = {**dict(task.details or {}), "stage": stage}
    attempt.stage = stage
    db.commit()


def _check_cancel(task: PaperTask) -> None:
    if task.cancel_requested_at:
        error = RuntimeError("Task cancellation was requested.")
        error.retryable = False
        error.error_code = "TASK_CANCELLED"
        raise error


def _mark_batch_item(db, task: PaperTask, status: str, error_message: str | None = None) -> None:
    item_id = (task.details or {}).get("batch_item_id")
    if not item_id:
        return
    item = db.get(ImportBatchItem, item_id)
    if item and item.status not in {"succeeded", "failed"}:
        item.status = status
        item.error_message = error_message
        item.details = {
            "stage": (task.details or {}).get("stage"),
            "queue": (task.details or {}).get("queue"),
        }


def dispatch_batch_window(db, batch_id: str) -> list[str]:
    batch = db.get(ImportBatch, batch_id)
    active = int(
        db.scalar(
            select(func.count())
            .select_from(ImportBatchItem)
            .where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.status.in_(("queued", "running", "retrying")),
            )
        )
        or 0
    )
    capacity = max(0, get_settings().batch_active_window - active)
    items = db.scalars(
        select(ImportBatchItem)
        .where(
            ImportBatchItem.batch_id == batch_id,
            ImportBatchItem.status == "pending",
            ImportBatchItem.paper_id.is_not(None),
        )
        .order_by(ImportBatchItem.created_at)
        .limit(capacity)
    ).all()
    task_ids = []
    for item in items:
        task, created = submit_process_task(
            db,
            item.paper_id,
            provider="batch",
            details={"batch_id": batch_id, "batch_item_id": item.item_id},
        )
        if created:
            item.status, item.attempts = "queued", item.attempts + 1
            task_ids.append(task.task_id)
        else:
            item.status, item.error_message = "failed", "Paper already has an active process task."
            if batch:
                batch.failed_items += 1
    return task_ids


def watchdog() -> dict:
    settings = get_settings()
    connection = redis.Redis.from_url(settings.redis_url)
    started = {
        job_id
        for name in QUEUE_NAMES
        for job_id in StartedJobRegistry(name, connection=connection).get_job_ids()
    }
    scheduled = {
        job_id: ScheduledJobRegistry(name, connection=connection)
        for name in QUEUE_NAMES
        for job_id in ScheduledJobRegistry(name, connection=connection).get_job_ids()
    }
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.task_orphan_grace_seconds)
    db = SessionLocal()
    recovered, promoted, reconciled = [], [], []
    try:
        for task in db.scalars(
            select(PaperTask).where(PaperTask.status == "running", PaperTask.updated_at < cutoff)
        ).all():
            if task.task_id in started:
                continue
            task.status = "queued"
            task.details = {
                **dict(task.details or {}),
                "stage": "retrying",
                "queue": {
                    **dict((task.details or {}).get("queue") or {}),
                    "error_code": "ORPHAN_TASK_RECOVERED",
                    "last_error": "Worker heartbeat disappeared; task was recovered.",
                },
            }
            recovered.append((task.task_id, f"{task.task_id}-recovery-{uuid.uuid4().hex[:8]}"))
        now = datetime.now(UTC)
        for task in db.scalars(select(PaperTask).where(PaperTask.status == "queued")).all():
            next_retry = ((task.details or {}).get("queue") or {}).get("next_retry_at")
            if (
                task.task_id in scheduled
                and next_retry
                and datetime.fromisoformat(next_retry) < now - timedelta(seconds=60)
            ):
                scheduled[task.task_id].requeue(task.task_id)
                promoted.append(task.task_id)
        for batch in db.scalars(
            select(ImportBatch).where(ImportBatch.status.in_(("processing", "failed")))
        ).all():
            active_tasks = db.scalars(
                select(PaperTask).where(
                    PaperTask.details["batch_id"].astext == batch.batch_id,
                    PaperTask.status.in_(("queued", "running")),
                )
            ).all()
            for task in active_tasks:
                item_id = (task.details or {}).get("batch_item_id")
                item = db.get(ImportBatchItem, item_id) if item_id else None
                if item:
                    item.status = "running" if task.status == "running" else "retrying"
                    item.error_message = task.error_message
            if active_tasks:
                batch.status = "processing"
            db.flush()
            rows = db.execute(
                select(ImportBatchItem.status, func.count())
                .where(ImportBatchItem.batch_id == batch.batch_id)
                .group_by(ImportBatchItem.status)
            ).all()
            counts = dict(rows)
            batch.completed_items = int(counts.get("succeeded", 0))
            batch.failed_items = int(counts.get("failed", 0))
            terminal = batch.completed_items + batch.failed_items
            if terminal == batch.total_items:
                batch.status = "failed" if batch.failed_items else "succeeded"
                reconciled.append(batch.batch_id)
        db.commit()
    finally:
        db.close()
    recovered_success, interrupted = [], []
    for task_id, job_id in recovered:
        try:
            enqueue_task(task_id, job_id=job_id)
            recovered_success.append(task_id)
        except Exception as exc:
            db = SessionLocal()
            try:
                task = db.get(PaperTask, task_id)
                if task and task.status == "queued":
                    task.status = "interrupted"
                    task.finished_at = datetime.now(UTC)
                    task.error_message = f"Worker recovery could not be queued: {exc}"
                    task.details = {
                        **dict(task.details or {}),
                        "stage": "interrupted",
                        "failed_stage": (task.details or {}).get("stage", "processing"),
                        "queue": {
                            **dict((task.details or {}).get("queue") or {}),
                            "error_code": "QUEUE_UNAVAILABLE",
                            "last_error": str(exc),
                        },
                    }
                    db.commit()
                    interrupted.append(task_id)
            finally:
                db.close()
    return {
        "recovered": recovered_success,
        "interrupted": interrupted,
        "promoted": promoted,
        "reconciled_batches": reconciled,
    }


def ensure_maintenance_jobs() -> None:
    connection = redis.Redis.from_url(get_settings().redis_url)
    try:
        Job.fetch("maintenance_watchdog", connection=connection)
    except Exception:
        Queue(MAINTENANCE_QUEUE, connection=connection).enqueue(
            watchdog, job_id="maintenance_watchdog", repeat=Repeat(times=525600, interval=60)
        )
    try:
        Job.fetch("maintenance_provider_metrics", connection=connection)
    except Exception:
        Queue(MAINTENANCE_QUEUE, connection=connection).enqueue(
            aggregate_provider_metrics,
            job_id="maintenance_provider_metrics",
            repeat=Repeat(times=8760, interval=3600),
        )
