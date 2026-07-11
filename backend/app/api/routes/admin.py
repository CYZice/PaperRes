from __future__ import annotations

from datetime import UTC, datetime, timedelta
from math import ceil

import redis
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from rq import Queue, Worker
from rq.job import Job
from rq.registry import FailedJobRegistry, ScheduledJobRegistry, StartedJobRegistry
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.ids import new_id
from app.db.session import get_db
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.operational_control import (
    ConfigAuditLog,
    ExecutionAttempt,
    ProviderCallEvent,
    ProviderChannel,
    ProviderConfig,
    ProviderCredential,
    ProviderRoleBinding,
)
from app.models.paper_task import PaperTask
from app.services.provider_control_service import ProviderControlService
from app.services.task_queue import QUEUE_NAMES, enqueue_task, watchdog

router = APIRouter(prefix="/api/v1/admin", tags=["Admin"])
ROLES = {"embedding", "structured", "llm", "vision", "rerank"}


class ProviderPatch(BaseModel):
    provider: str = "dashscope"
    base_url: str
    model: str
    enabled: bool = True
    timeout_seconds: int = Field(ge=1, le=1800)
    max_concurrency: int = Field(ge=1, le=100)
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    breaker_threshold: int = Field(default=5, ge=1, le=100)
    breaker_cooldown_seconds: int = Field(default=60, ge=1, le=3600)


class CredentialCreate(BaseModel):
    alias: str = Field(min_length=1, max_length=100)
    api_key: str = Field(min_length=8)
    weight: float = Field(default=1.0, gt=0, le=100)


class CredentialPatch(BaseModel):
    alias: str | None = Field(default=None, min_length=1, max_length=100)
    api_key: str | None = Field(default=None, min_length=8)
    weight: float | None = Field(default=None, gt=0, le=100)


class ChannelRole(BaseModel):
    role: str
    model: str = Field(min_length=1, max_length=200)
    enabled: bool = True
    timeout_seconds: int = Field(default=60, ge=1, le=1800)
    max_concurrency: int = Field(default=1, ge=1, le=100)
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    breaker_threshold: int = Field(default=5, ge=1, le=100)
    breaker_cooldown_seconds: int = Field(default=60, ge=1, le=3600)


class ChannelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    provider: str = "dashscope"
    base_url: str = Field(min_length=8)
    enabled: bool = True
    roles: list[ChannelRole] = Field(min_length=1)
    keys: list[CredentialCreate] = Field(default_factory=list)


class ChannelPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    provider: str | None = None
    base_url: str | None = Field(default=None, min_length=8)
    enabled: bool | None = None
    roles: list[ChannelRole] | None = None


class ChannelTest(BaseModel):
    role: str
    credential_id: str


class RepresentationRepair(BaseModel):
    paper_ids: list[str] = Field(default_factory=list, max_length=500)
    dry_run: bool = True


def _connection():
    return redis.Redis.from_url(get_settings().redis_url)


def _credential(row: ProviderCredential) -> dict:
    return {
        "credential_id": row.credential_id,
        "alias": row.alias,
        "key_suffix": row.key_suffix,
        "status": row.status,
        "weight": row.weight,
        "cooldown_until": row.cooldown_until,
        "consecutive_failures": row.consecutive_failures,
        "last_error_code": row.last_error_code,
        "last_success_at": row.last_success_at,
        "last_failure_at": row.last_failure_at,
        "created_at": row.created_at,
    }


def _channel(db: Session, row: ProviderChannel) -> dict:
    bindings = db.scalars(
        select(ProviderRoleBinding)
        .where(ProviderRoleBinding.channel_id == row.channel_id)
        .order_by(ProviderRoleBinding.role)
    ).all()
    key_count = int(
        db.scalar(
            select(func.count())
            .select_from(ProviderCredential)
            .where(ProviderCredential.channel_id == row.channel_id)
        )
        or 0
    )
    return {
        "channel_id": row.channel_id,
        "name": row.name,
        "provider": row.provider,
        "base_url": row.base_url,
        "enabled": row.enabled,
        "config_version": row.config_version,
        "roles": [
            {
                column.name: getattr(binding, column.name)
                for column in ProviderRoleBinding.__table__.columns
                if column.name not in {"binding_id", "channel_id"}
            }
            for binding in bindings
        ],
        "key_count": key_count,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _validate_roles(roles: list[ChannelRole]) -> None:
    values = [item.role for item in roles]
    invalid = sorted(set(values) - ROLES)
    if invalid:
        raise HTTPException(status_code=400, detail=f"Unknown roles: {', '.join(invalid)}")
    if len(values) != len(set(values)):
        raise HTTPException(status_code=400, detail="Channel roles must be unique.")


def _add_channel_bindings(db: Session, channel_id: str, roles: list[ChannelRole]) -> None:
    _validate_roles(roles)
    occupied = db.scalars(
        select(ProviderRoleBinding.role).where(
            ProviderRoleBinding.role.in_([item.role for item in roles])
        )
    ).all()
    if occupied:
        raise HTTPException(
            status_code=409, detail=f"Roles already assigned: {', '.join(sorted(occupied))}"
        )
    for item in roles:
        db.add(
            ProviderRoleBinding(
                binding_id=new_id("binding"), channel_id=channel_id, **item.model_dump()
            )
        )


def _add_channel_key(db: Session, channel_id: str, body: CredentialCreate) -> ProviderCredential:
    control = ProviderControlService(get_settings())
    try:
        encrypted = control.cipher.encrypt(body.api_key)
    except ValueError as exc:
        raise HTTPException(
            status_code=503, detail={"code": "ADMIN_MASTER_KEY_NOT_CONFIGURED", "message": str(exc)}
        ) from exc
    row = ProviderCredential(
        credential_id=new_id("credential"),
        channel_id=channel_id,
        provider_config_id=None,
        alias=body.alias,
        encrypted_api_key=encrypted,
        key_suffix=body.api_key[-4:],
        key_fingerprint=control.fingerprint(body.api_key),
        weight=body.weight,
    )
    db.add(row)
    return row


def _audit(
    db: Session,
    request: Request,
    action: str,
    target_type: str,
    target_id: str,
    changes: dict | None = None,
) -> None:
    db.add(
        ConfigAuditLog(
            audit_id=new_id("audit"),
            action=action,
            target_type=target_type,
            target_id=target_id,
            changes=changes,
            request_id=request.headers.get("x-request-id"),
        )
    )


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    since = datetime.now(UTC) - timedelta(hours=24)
    task_rows = db.execute(select(PaperTask.status, func.count()).group_by(PaperTask.status)).all()
    batch_rows = db.execute(
        select(ImportBatch.status, func.count()).group_by(ImportBatch.status)
    ).all()
    events = db.scalars(
        select(ProviderCallEvent).where(ProviderCallEvent.created_at >= since)
    ).all()
    latencies = sorted(event.latency_ms for event in events)
    percentile = lambda value: (
        latencies[min(len(latencies) - 1, ceil(len(latencies) * value) - 1)] if latencies else 0
    )
    error_counts = {}
    for event in events:
        if event.error_code:
            error_counts[event.error_code] = error_counts.get(event.error_code, 0) + 1
    workers = Worker.all(connection=_connection())
    now = datetime.now(UTC)
    recent_batches = db.scalars(
        select(ImportBatch).order_by(ImportBatch.updated_at.desc()).limit(20)
    ).all()
    return {
        "tasks": dict(task_rows),
        "batches": dict(batch_rows),
        "provider_24h": {
            "calls": len(events),
            "success": sum(event.status == "success" for event in events),
            "errors": error_counts,
            "p50_ms": percentile(0.5),
            "p95_ms": percentile(0.95),
        },
        "workers": [
            {
                "name": worker.name,
                "state": str(worker.get_state()),
                "queues": [queue.name for queue in worker.queues],
                "last_heartbeat": worker.last_heartbeat,
                "healthy": bool(
                    worker.last_heartbeat and worker.last_heartbeat >= now - timedelta(seconds=90)
                ),
            }
            for worker in workers
        ],
        "recent_batches": [
            {
                "batch_id": batch.batch_id,
                "source": batch.source,
                "status": batch.status,
                "total_items": batch.total_items,
                "completed_items": batch.completed_items,
                "failed_items": batch.failed_items,
                "updated_at": batch.updated_at,
            }
            for batch in recent_batches
        ],
    }


@router.get("/queues")
def queues():
    connection = _connection()
    return {
        "items": [
            {
                "name": name,
                "queued": Queue(name, connection=connection).count,
                "started": len(StartedJobRegistry(name, connection=connection).get_job_ids()),
                "scheduled": len(ScheduledJobRegistry(name, connection=connection).get_job_ids()),
                "failed": len(FailedJobRegistry(name, connection=connection).get_job_ids()),
                "paused": bool(connection.get(f"admin:queue:paused:{name}")),
            }
            for name in QUEUE_NAMES
        ]
    }


@router.post("/queues/{name}/pause")
def pause_queue(name: str):
    if name not in QUEUE_NAMES:
        raise HTTPException(status_code=404, detail="Unknown queue.")
    connection = _connection()
    connection.set(f"admin:queue:paused:{name}", "1")
    source, target = (
        Queue(name, connection=connection),
        Queue(f"{name}-paused", connection=connection),
    )
    for job_id in list(source.job_ids):
        job = Job.fetch(job_id, connection=connection)
        source.remove(job, delete_job=False)
        target.enqueue_job(job)
    return {"name": name, "paused": True}


@router.post("/queues/{name}/resume")
def resume_queue(name: str):
    if name not in QUEUE_NAMES:
        raise HTTPException(status_code=404, detail="Unknown queue.")
    connection = _connection()
    connection.delete(f"admin:queue:paused:{name}")
    source, target = (
        Queue(f"{name}-paused", connection=connection),
        Queue(name, connection=connection),
    )
    for job_id in list(source.job_ids):
        job = Job.fetch(job_id, connection=connection)
        source.remove(job, delete_job=False)
        target.enqueue_job(job)
    return {"name": name, "paused": False}


@router.get("/import-batches/{batch_id}/items")
def batch_items(batch_id: str, page: int = 1, page_size: int = 50, db: Session = Depends(get_db)):
    if not db.get(ImportBatch, batch_id):
        raise HTTPException(status_code=404, detail="Import batch not found.")
    statement = (
        select(ImportBatchItem)
        .where(ImportBatchItem.batch_id == batch_id)
        .order_by(ImportBatchItem.created_at)
    )
    total = int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    rows = db.scalars(statement.offset((page - 1) * page_size).limit(page_size)).all()
    item_ids = [row.item_id for row in rows]
    task_rows = (
        db.scalars(
            select(PaperTask)
            .where(PaperTask.details["batch_item_id"].astext.in_(item_ids))
            .order_by(PaperTask.created_at.desc())
        ).all()
        if item_ids
        else []
    )
    tasks = {}
    for task in task_rows:
        tasks.setdefault((task.details or {}).get("batch_item_id"), task)
    return {
        "items": [
            {
                "item_id": row.item_id,
                "source_key": row.source_key,
                "paper_id": row.paper_id,
                "status": row.status,
                "attempts": row.attempts,
                "error_message": row.error_message,
                "details": row.details,
                "task_id": tasks[row.item_id].task_id if row.item_id in tasks else None,
                "stage": row.status
                if row.status in {"succeeded", "failed"}
                else (
                    (tasks[row.item_id].details or {}).get("stage")
                    if row.item_id in tasks
                    else None
                ),
                "queue": (tasks[row.item_id].details or {}).get("queue")
                if row.item_id in tasks
                else None,
            }
            for row in rows
        ],
        "pagination": {"page": page, "page_size": page_size, "total": total},
    }


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: str, request: Request, db: Session = Depends(get_db)):
    task = db.get(PaperTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    task.status, task.error_message, task.finished_at, task.cancel_requested_at = (
        "queued",
        None,
        None,
        None,
    )
    task.details = {
        **dict(task.details or {}),
        "stage": "queued",
        "queue": {**dict((task.details or {}).get("queue") or {}), "next_retry_at": None},
    }
    item_id = (task.details or {}).get("batch_item_id")
    if item_id:
        item = db.get(ImportBatchItem, item_id)
        if item:
            item.status, item.error_message = "queued", None
            batch = db.get(ImportBatch, item.batch_id)
            if batch:
                batch.status = "processing"
    _audit(db, request, "task.retry", "task", task_id)
    db.commit()
    return {
        "task_id": task_id,
        "job_id": enqueue_task(task_id, f"{task_id}-manual-{new_id('job')}"),
    }


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, request: Request, db: Session = Depends(get_db)):
    task = db.get(PaperTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    task.cancel_requested_at = datetime.now(UTC)
    if task.status in {"queued", "retrying"}:
        task.status, task.finished_at = "failed", datetime.now(UTC)
        task.error_message = "Task was cancelled by an administrator."
    _audit(db, request, "task.cancel", "task", task_id)
    db.commit()
    return {"task_id": task_id, "status": task.status, "cancel_requested": True}


@router.post("/tasks/{task_id}/reconcile")
def reconcile_task(task_id: str, request: Request, db: Session = Depends(get_db)):
    if not db.get(PaperTask, task_id):
        raise HTTPException(status_code=404, detail="Task not found.")
    _audit(db, request, "task.reconcile", "task", task_id)
    db.commit()
    result = watchdog()
    return {"task_id": task_id, **result}


@router.get("/provider-channels")
def provider_channels(db: Session = Depends(get_db)):
    rows = db.scalars(
        select(ProviderChannel).order_by(ProviderChannel.created_at, ProviderChannel.channel_id)
    ).all()
    return {
        "items": [_channel(db, row) for row in rows],
        "secrets_ready": bool(get_settings().admin_secrets_master_key),
    }


@router.post("/provider-channels", status_code=201)
def create_provider_channel(body: ChannelCreate, request: Request, db: Session = Depends(get_db)):
    if body.provider.lower() != "dashscope":
        raise HTTPException(status_code=400, detail="Only dashscope channels are implemented.")
    if not body.base_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="base_url must use http or https.")
    channel = ProviderChannel(
        channel_id=new_id("channel"),
        name=body.name,
        provider=body.provider,
        base_url=body.base_url.rstrip("/"),
        enabled=body.enabled,
    )
    try:
        db.add(channel)
        db.flush()
        _add_channel_bindings(db, channel.channel_id, body.roles)
        credentials = [_add_channel_key(db, channel.channel_id, item) for item in body.keys]
        _audit(
            db,
            request,
            "channel.create",
            "provider_channel",
            channel.channel_id,
            {
                "name": channel.name,
                "roles": [item.role for item in body.roles],
                "keys": [
                    {"alias": item.alias, "key_suffix": item.api_key[-4:]} for item in body.keys
                ],
            },
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Channel name, role, key, or alias already exists."
        ) from exc
    _connection().incr("provider:config:version")
    return {**_channel(db, channel), "keys": [_credential(item) for item in credentials]}


@router.get("/provider-channels/{channel_id}")
def get_provider_channel(channel_id: str, db: Session = Depends(get_db)):
    row = db.get(ProviderChannel, channel_id)
    if not row:
        raise HTTPException(status_code=404, detail="Provider channel not found.")
    return _channel(db, row)


@router.patch("/provider-channels/{channel_id}")
def update_provider_channel(
    channel_id: str, body: ChannelPatch, request: Request, db: Session = Depends(get_db)
):
    row = db.get(ProviderChannel, channel_id)
    if not row:
        raise HTTPException(status_code=404, detail="Provider channel not found.")
    values = body.model_dump(exclude_unset=True, exclude={"roles"})
    if values.get("base_url") and not values["base_url"].startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="base_url must use http or https.")
    for key, value in values.items():
        setattr(row, key, value.rstrip("/") if key == "base_url" else value)
    if body.roles is not None:
        _validate_roles(body.roles)
        db.execute(delete(ProviderRoleBinding).where(ProviderRoleBinding.channel_id == channel_id))
        db.flush()
        _add_channel_bindings(db, channel_id, body.roles)
    row.config_version += 1
    _audit(
        db,
        request,
        "channel.update",
        "provider_channel",
        channel_id,
        {"fields": sorted(body.model_fields_set)},
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Channel name or role is already assigned."
        ) from exc
    _connection().incr("provider:config:version")
    return _channel(db, row)


@router.get("/provider-channels/{channel_id}/keys")
def channel_keys(channel_id: str, db: Session = Depends(get_db)):
    if not db.get(ProviderChannel, channel_id):
        raise HTTPException(status_code=404, detail="Provider channel not found.")
    rows = db.scalars(
        select(ProviderCredential)
        .where(ProviderCredential.channel_id == channel_id)
        .order_by(ProviderCredential.created_at)
    ).all()
    return {"items": [_credential(row) for row in rows]}


@router.post("/provider-channels/{channel_id}/keys", status_code=201)
def add_channel_key(
    channel_id: str, body: CredentialCreate, request: Request, db: Session = Depends(get_db)
):
    if not db.get(ProviderChannel, channel_id):
        raise HTTPException(status_code=404, detail="Provider channel not found.")
    try:
        row = _add_channel_key(db, channel_id, body)
        _audit(
            db,
            request,
            "credential.create",
            "credential",
            row.credential_id,
            {"channel_id": channel_id, "alias": row.alias, "key_suffix": row.key_suffix},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Key or alias already exists.") from exc
    return _credential(row)


@router.post("/provider-channels/{channel_id}/test")
def test_provider_channel(channel_id: str, body: ChannelTest, db: Session = Depends(get_db)):
    channel = db.get(ProviderChannel, channel_id)
    binding = db.scalar(
        select(ProviderRoleBinding).where(
            ProviderRoleBinding.channel_id == channel_id, ProviderRoleBinding.role == body.role
        )
    )
    credential = db.get(ProviderCredential, body.credential_id)
    if not channel or not binding or not credential or credential.channel_id != channel_id:
        raise HTTPException(status_code=404, detail="Channel, role, or credential not found.")
    if body.role == "vision":
        raise HTTPException(
            status_code=400,
            detail="Vision credentials require an explicit image request and are not tested automatically.",
        )
    key = ProviderControlService(get_settings()).cipher.decrypt(credential.encrypted_api_key)
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    if body.role == "embedding":
        path, payload = (
            "/embeddings",
            {
                "model": binding.model,
                "input": ["healthcheck"],
                "dimensions": get_settings().embedding_dimension,
            },
        )
    elif body.role == "rerank":
        path, payload = (
            "/reranks",
            {
                "model": binding.model,
                "query": "healthcheck",
                "documents": ["relevant", "other"],
                "top_n": 1,
            },
        )
    else:
        path, payload = (
            "/chat/completions",
            {
                "model": binding.model,
                "messages": [{"role": "user", "content": "Reply OK"}],
                "max_tokens": 2,
            },
        )
    started = datetime.now(UTC)
    try:
        response = requests.post(
            f"{channel.base_url.rstrip('/')}{path}",
            headers=headers,
            json=payload,
            timeout=(3, min(10, binding.timeout_seconds)),
        )
        healthy = response.status_code < 400
        credential.last_success_at = datetime.now(UTC) if healthy else credential.last_success_at
        credential.last_failure_at = None if healthy else datetime.now(UTC)
        credential.last_error_code = None if healthy else f"HTTP_{response.status_code}"
        db.commit()
        return {
            "channel_id": channel_id,
            "credential_id": credential.credential_id,
            "role": body.role,
            "healthy": healthy,
            "status_code": response.status_code,
            "latency_ms": int((datetime.now(UTC) - started).total_seconds() * 1000),
        }
    except requests.RequestException as exc:
        return {
            "channel_id": channel_id,
            "credential_id": credential.credential_id,
            "role": body.role,
            "healthy": False,
            "error": type(exc).__name__,
        }


@router.post("/representations/repair")
def repair_representations(body: RepresentationRepair, db: Session = Depends(get_db)):
    signature = or_(
        EvidenceRepresentation.text.ilike('%"image_source"%'),
        EvidenceRepresentation.text.ilike("%{'image_source'%"),
    )
    base = (
        select(EvidenceUnit.paper_id, EvidenceRepresentation.representation_id)
        .join(
            EvidenceRepresentation, EvidenceRepresentation.evidence_id == EvidenceUnit.evidence_id
        )
        .where(EvidenceRepresentation.is_active.is_(True), signature)
    )
    if body.paper_ids:
        base = base.where(EvidenceUnit.paper_id.in_(body.paper_ids))
    rows = db.execute(base).all()
    affected = sorted({row.paper_id for row in rows})
    if body.dry_run:
        return {
            "dry_run": True,
            "representation_count": len(rows),
            "paper_count": len(affected),
            "paper_ids": affected,
        }
    targets = list(dict.fromkeys(body.paper_ids or affected))
    task_ids = []
    for paper_id in targets:
        current = db.scalar(
            select(PaperTask)
            .where(
                PaperTask.paper_id == paper_id,
                PaperTask.operation == "repair_representations",
                PaperTask.status.in_(("queued", "running", "retrying")),
            )
            .limit(1)
        )
        if current:
            task_ids.append(current.task_id)
            continue
        task = PaperTask(
            task_id=new_id("task"),
            paper_id=paper_id,
            operation="repair_representations",
            provider=None,
            status="queued",
            progress=0.0,
            details={
                "stage": "queued",
                "options": {"force": True},
                "queue": {"attempt": 0, "max_attempts": 4},
            },
        )
        db.add(task)
        db.commit()
        try:
            job_id = enqueue_task(task.task_id)
            task.details = {
                **dict(task.details or {}),
                "queue": {**dict((task.details or {}).get("queue") or {}), "job_id": job_id},
            }
        except Exception as exc:
            task.status, task.error_message = "failed", f"Task queue unavailable: {exc}"
        db.commit()
        task_ids.append(task.task_id)
    return {
        "dry_run": False,
        "representation_count": len(rows),
        "paper_count": len(targets),
        "task_ids": task_ids,
    }


@router.get("/providers")
def providers(db: Session = Depends(get_db)):
    settings = get_settings()
    rows = {row.role: row for row in db.scalars(select(ProviderConfig)).all()}
    items = []
    for role in sorted(ROLES):
        row, env = rows.get(role), getattr(settings, f"{role}_endpoint")
        items.append(
            {
                "role": role,
                "source": "database" if row else "env",
                "provider": row.provider if row else env.provider,
                "base_url": row.base_url if row else env.base_url,
                "model": row.model if row else env.model,
                "enabled": row.enabled if row else env.enabled,
                "timeout_seconds": row.timeout_seconds if row else env.timeout_seconds,
                "max_concurrency": row.max_concurrency
                if row
                else (2 if role in {"embedding", "rerank"} else 1),
                "rpm_limit": row.rpm_limit if row else None,
                "tpm_limit": row.tpm_limit if row else None,
                "breaker_threshold": row.breaker_threshold if row else 5,
                "breaker_cooldown_seconds": row.breaker_cooldown_seconds if row else 60,
                "breaker_open": bool(_connection().get(f"provider:breaker:{role}")),
            }
        )
    return {"items": items}


@router.patch("/providers/{role}")
def update_provider(
    role: str, body: ProviderPatch, request: Request, db: Session = Depends(get_db)
):
    if role not in ROLES:
        raise HTTPException(status_code=404, detail="Unknown provider role.")
    row = db.scalar(select(ProviderConfig).where(ProviderConfig.role == role))
    values = body.model_dump()
    if row is None:
        row = ProviderConfig(provider_config_id=new_id("provider"), role=role, **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
        row.config_version += 1
    _audit(
        db,
        request,
        "provider.update",
        "provider",
        role,
        {key: value for key, value in values.items() if key != "base_url"},
    )
    db.commit()
    _connection().incr("provider:config:version")
    return {"role": role, "config_version": row.config_version}


@router.get("/providers/{role}/keys")
def provider_keys(role: str, db: Session = Depends(get_db)):
    config = db.scalar(select(ProviderConfig).where(ProviderConfig.role == role))
    if not config:
        return {
            "items": [],
            "env_key_configured": bool(getattr(get_settings(), f"{role}_endpoint").api_key),
        }
    rows = db.scalars(
        select(ProviderCredential)
        .where(ProviderCredential.provider_config_id == config.provider_config_id)
        .order_by(ProviderCredential.created_at)
    ).all()
    return {
        "items": [_credential(row) for row in rows],
        "env_key_configured": bool(getattr(get_settings(), f"{role}_endpoint").api_key),
    }


@router.post("/providers/{role}/keys")
def add_provider_key(
    role: str, body: CredentialCreate, request: Request, db: Session = Depends(get_db)
):
    config = db.scalar(select(ProviderConfig).where(ProviderConfig.role == role))
    if not config:
        raise HTTPException(status_code=400, detail="Create the provider configuration first.")
    control = ProviderControlService(get_settings())
    row = ProviderCredential(
        credential_id=new_id("credential"),
        provider_config_id=config.provider_config_id,
        alias=body.alias,
        encrypted_api_key=control.cipher.encrypt(body.api_key),
        key_suffix=body.api_key[-4:],
        key_fingerprint=control.fingerprint(body.api_key),
        weight=body.weight,
    )
    db.add(row)
    _audit(
        db,
        request,
        "credential.create",
        "credential",
        row.credential_id,
        {"alias": row.alias, "key_suffix": row.key_suffix},
    )
    db.commit()
    return _credential(row)


@router.patch("/provider-keys/{credential_id}")
def update_provider_key(
    credential_id: str, body: CredentialPatch, request: Request, db: Session = Depends(get_db)
):
    row = db.get(ProviderCredential, credential_id)
    if not row:
        raise HTTPException(status_code=404, detail="Credential not found.")
    if body.alias is not None:
        row.alias = body.alias
    if body.weight is not None:
        row.weight = body.weight
    if body.api_key is not None:
        control = ProviderControlService(get_settings())
        row.encrypted_api_key = control.cipher.encrypt(body.api_key)
        row.key_suffix = body.api_key[-4:]
        row.key_fingerprint = control.fingerprint(body.api_key)
    _audit(
        db,
        request,
        "credential.update",
        "credential",
        credential_id,
        {"alias": row.alias, "key_suffix": row.key_suffix},
    )
    db.commit()
    return _credential(row)


@router.post("/provider-keys/{credential_id}/enable")
def enable_provider_key(credential_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(ProviderCredential, credential_id)
    if not row:
        raise HTTPException(status_code=404, detail="Credential not found.")
    row.status, row.cooldown_until, row.consecutive_failures = "active", None, 0
    _audit(db, request, "credential.enable", "credential", credential_id)
    db.commit()
    return _credential(row)


@router.post("/provider-keys/{credential_id}/disable")
def disable_provider_key(credential_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(ProviderCredential, credential_id)
    if not row:
        raise HTTPException(status_code=404, detail="Credential not found.")
    row.status = "disabled"
    _audit(db, request, "credential.disable", "credential", credential_id)
    db.commit()
    return _credential(row)


@router.post("/provider-keys/{credential_id}/test")
def test_provider_key(credential_id: str, db: Session = Depends(get_db)):
    row = db.get(ProviderCredential, credential_id)
    if not row:
        raise HTTPException(status_code=404, detail="Credential not found.")
    config = db.get(ProviderConfig, row.provider_config_id)
    key = ProviderControlService(get_settings()).cipher.decrypt(row.encrypted_api_key)
    started = datetime.now(UTC)
    try:
        response = requests.get(
            f"{config.base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=(3, 10),
        )
        return {
            "credential_id": credential_id,
            "healthy": response.status_code < 400,
            "status_code": response.status_code,
            "latency_ms": int((datetime.now(UTC) - started).total_seconds() * 1000),
        }
    except requests.RequestException as exc:
        return {"credential_id": credential_id, "healthy": False, "error": type(exc).__name__}


@router.get("/provider-events")
def provider_events(
    role: str | None = None,
    error_code: str | None = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
):
    statement = select(ProviderCallEvent).order_by(ProviderCallEvent.created_at.desc())
    if role:
        statement = statement.where(ProviderCallEvent.role == role)
    if error_code:
        statement = statement.where(ProviderCallEvent.error_code == error_code)
    rows = db.scalars(statement.offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "items": [
            {
                "event_id": row.event_id,
                "role": row.role,
                "provider": row.provider,
                "model": row.model,
                "credential_id": row.credential_id,
                "operation": row.operation,
                "status": row.status,
                "error_code": row.error_code,
                "http_status": row.http_status,
                "latency_ms": row.latency_ms,
                "attempt": row.attempt,
                "request_id": row.request_id,
                "trace_id": row.trace_id,
                "created_at": row.created_at,
            }
            for row in rows
        ]
    }


@router.get("/attempts")
def attempts(
    owner_id: str | None = None, page: int = 1, page_size: int = 50, db: Session = Depends(get_db)
):
    statement = select(ExecutionAttempt).order_by(ExecutionAttempt.started_at.desc())
    if owner_id:
        statement = statement.where(ExecutionAttempt.owner_id == owner_id)
    rows = db.scalars(statement.offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "items": [
            {
                column.name: getattr(row, column.name)
                for column in ExecutionAttempt.__table__.columns
            }
            for row in rows
        ]
    }
