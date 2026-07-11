from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from time import perf_counter

import redis
import requests
from fastapi import APIRouter
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import engine
from app.schemas.v1 import HealthResponse, SystemHealthResponse
from rq.registry import ScheduledJobRegistry
from app.services.task_queue import QUEUE_NAMES

router = APIRouter(tags=["System"])


@router.get("/health", response_model=HealthResponse)
def health_check() -> dict[str, str]:
    return {"status": "ok"}


def _component(name: str, check) -> dict:
    started = perf_counter()
    try:
        detail = check()
        return {
            "name": name,
            "status": "healthy",
            "latency_ms": round((perf_counter() - started) * 1000),
            "detail": detail,
        }
    except Exception as exc:  # Health reporting must never take the API down.
        return {
            "name": name,
            "status": "unavailable",
            "latency_ms": round((perf_counter() - started) * 1000),
            "detail": str(exc),
        }


@router.get("/api/v1/system/health", response_model=SystemHealthResponse)
def system_health() -> dict:
    """Return dependency readiness without exposing connection strings or secrets."""
    settings = get_settings()
    def postgres_check():
        with engine.connect() as connection:
            return connection.execute(text("SELECT 1")).scalar()

    checks = [
        {"name": "api", "status": "healthy", "latency_ms": 0, "detail": "FastAPI reachable"},
    ]

    def remote(name: str, url: str, enabled: bool = True) -> dict:
        if not enabled:
            return {"name": name, "status": "not_configured", "latency_ms": 0, "detail": "disabled"}
        return _component(name, lambda: requests.get(url, timeout=2).status_code)

    jobs = {
        "postgres": lambda: _component("postgres", postgres_check),
        "redis": lambda: _component("redis", lambda: redis.Redis.from_url(settings.redis_url, socket_timeout=2).ping()),
        "mineru": lambda: remote("mineru", settings.mineru_base_url, bool(settings.mineru_api_token)),
    }
    executor = ThreadPoolExecutor(max_workers=len(jobs))
    futures = {executor.submit(job): name for name, job in jobs.items()}
    try:
        for future in as_completed(futures, timeout=2.5):
            checks.append(future.result())
    except TimeoutError:
        pass
    finally:
        pending = {name for future, name in futures.items() if not future.done()}
        checks.extend({"name": name, "status": "unavailable", "latency_ms": 2500, "detail": "health check timeout"} for name in pending)
        executor.shutdown(wait=False, cancel_futures=True)
    configured = all(
        endpoint.provider != "fake" and endpoint.base_url and endpoint.api_key
        for endpoint in settings.model_endpoints
        if endpoint.enabled
    )
    checks.append(
        {
            "name": "model_gateway",
            "status": "healthy" if configured else "not_configured",
            "latency_ms": 0,
            "detail": "real providers configured" if configured else "one or more enabled real model endpoints are incomplete",
        }
    )
    connection = redis.Redis.from_url(settings.redis_url)
    overdue = sum(len(ScheduledJobRegistry(name, connection=connection).get_expired_job_ids()) for name in QUEUE_NAMES)
    scheduled = sum(len(ScheduledJobRegistry(name, connection=connection).get_job_ids()) for name in QUEUE_NAMES)
    checks.append({
        "name": "rq_scheduler",
        "status": "unavailable" if overdue else "healthy",
        "latency_ms": 0,
        "detail": {"scheduled": scheduled, "overdue": overdue},
    })
    unavailable = any(item["status"] == "unavailable" for item in checks)
    degraded = unavailable or any(item["status"] == "not_configured" for item in checks)
    return {
        "status": "degraded" if degraded else "healthy",
        "checked_at": datetime.now(UTC).isoformat(),
        "components": checks,
        "capabilities": ["paper_catalog", "agent_api", "pipeline"],
    }
