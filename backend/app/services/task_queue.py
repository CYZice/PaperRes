from __future__ import annotations

from datetime import UTC, datetime

import redis
from rq import Queue, Retry, get_current_job

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.models.workflow_run import WorkflowRun
from app.schemas.v1 import CitationGroundRequest, EvidencePackRequest
from app.services.embedding_index_service import EmbeddingIndexService
from app.services.enrichment_service import EnrichmentService
from app.services.evidence_builder import EvidenceBuilderService
from app.services.mineru_service import MinerUService
from app.services.workflow_service import CitationGroundingWorkflow, EvidencePackWorkflow


def enqueue_task(task_id: str) -> str:
    settings = get_settings()
    queue = Queue("literature", connection=redis.Redis.from_url(settings.redis_url))
    job = queue.enqueue(execute_task, task_id, job_id=task_id, retry=Retry(max=3, interval=[10, 30, 90]))
    return job.id


def enqueue_workflow(run_id: str) -> str:
    settings = get_settings()
    queue = Queue("literature", connection=redis.Redis.from_url(settings.redis_url))
    job = queue.enqueue(execute_workflow, run_id, job_id=run_id, retry=Retry(max=3, interval=[10, 30, 90]))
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
        details["queue"] = queue_details
        details["stage"] = "claim_extraction" if run.workflow == "citation_grounding" else "retrieval_and_judging"
        run.details, run.status, run.progress, run.started_at, run.error_message = (
            details, "running", 0.1, datetime.now(UTC), None
        )
        db.commit()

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
        run.result_payload, run.status, run.progress, run.finished_at = result, "succeeded", 1.0, datetime.now(UTC)
        run.details = {**dict(run.details or {}), "stage": "succeeded"}
        db.commit()
    except Exception as exc:
        db.rollback()
        run = db.get(WorkflowRun, run_id)
        job = get_current_job()
        will_retry = bool(job and job.retries_left)
        if run:
            details = dict(run.details or {})
            queue_details = dict(details.get("queue") or {})
            queue_details["last_error"] = str(exc)
            details["queue"] = queue_details
            details["stage"] = "retrying" if will_retry else "failed"
            run.details, run.error_message = details, str(exc)
            if will_retry:
                run.status, run.progress, run.finished_at = "queued", 0.0, None
            else:
                run.status, run.finished_at = "failed", datetime.now(UTC)
            db.commit()
        raise
    finally:
        db.close()


def execute_task(task_id: str) -> None:
    """RQ entry point. Each job owns a fresh session and one exact task."""
    db = SessionLocal()
    try:
        task = db.get(PaperTask, task_id)
        if not task or task.status in {"succeeded", "stale"}:
            return
        paper = db.get(Paper, task.paper_id)
        if not paper:
            raise RuntimeError("Task paper no longer exists.")
        task.status, task.started_at, task.error_message = "running", datetime.now(UTC), None
        details = dict(task.details or {})
        details["queue"] = {**dict(details.get("queue") or {}), "attempt": int((details.get("queue") or {}).get("attempt", 0)) + 1}
        task.details = details
        if task.operation == "parse":
            paper.parse_status = "running"
        elif task.operation == "enrich_multimodal":
            paper.multimodal_status = "running"
        db.commit()

        options = details.get("options") or {}
        if task.operation == "parse":
            MinerUService(db, get_settings()).run_task(paper, task, force=bool(options.get("force")))
        elif task.operation == "build_evidence":
            EvidenceBuilderService(db, get_settings()).build_for_paper(paper, task, force=bool(options.get("force")), full_rebuild=bool(options.get("full_rebuild")))
        elif task.operation == "embed":
            result = EmbeddingIndexService(db, get_settings()).build_for_paper(paper, force_rebuild=bool(options.get("force")))
            details = dict(task.details or {})
            details["result"] = {"embedded": result.embedded_count, "skipped": result.skipped_count}
            task.details = details
        elif task.operation == "enrich_multimodal":
            EnrichmentService(db, get_settings()).enrich_paper(paper, task=task, force=bool(options.get("force")))
        else:
            raise RuntimeError(f"Unsupported task operation: {task.operation}")

        task.status, task.progress, task.finished_at = "succeeded", 1.0, datetime.now(UTC)
        db.commit()
    except Exception as exc:
        db.rollback()
        task = db.get(PaperTask, task_id)
        if task:
            task.status, task.error_message, task.finished_at = "failed", str(exc), datetime.now(UTC)
            paper = db.get(Paper, task.paper_id)
            if paper:
                if task.operation == "parse":
                    paper.parse_status = "failed"
                elif task.operation == "build_evidence":
                    paper.evidence_status = "failed"
                elif task.operation == "embed":
                    paper.embedding_status = "failed"
                elif task.operation == "enrich_multimodal":
                    paper.multimodal_status = "failed"
            db.commit()
        raise
    finally:
        db.close()
