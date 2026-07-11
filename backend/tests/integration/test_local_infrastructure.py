from __future__ import annotations

import os
import time
from datetime import timedelta

import psycopg
import pytest
import redis
from rq import Queue, SimpleWorker
from rq.scheduler import RQScheduler

pytestmark = pytest.mark.integration
REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:16380/0")
POSTGRES_DSN = os.getenv(
    "TEST_POSTGRES_DSN",
    "postgresql://literature_test:literature_test@127.0.0.1:15433/literature_kb_test",
)


def probe(value: str) -> str:
    return value


@pytest.fixture(scope="module", autouse=True)
def local_infrastructure():
    if os.getenv("RUN_REAL_INFRA_TESTS") != "1":
        pytest.skip("Run backend/scripts/run_local_integration_tests.ps1.")


def test_real_postgres_redis_and_rq_round_trip():
    connection = redis.Redis.from_url(REDIS_URL)
    connection.flushdb()
    assert connection.ping()
    with psycopg.connect(POSTGRES_DSN) as database:
        assert database.execute("SELECT 1").fetchone() == (1,)

    queue = Queue("local-integration", connection=connection)
    job = queue.enqueue(probe, "ready")
    SimpleWorker([queue], connection=connection).work(burst=True)
    job.refresh()
    assert job.return_value() == "ready"


def test_real_rq_scheduled_job_is_promoted_and_executed():
    connection = redis.Redis.from_url(REDIS_URL)
    queue = Queue("local-scheduled", connection=connection)
    job = queue.enqueue_in(timedelta(seconds=1), probe, "scheduled")
    time.sleep(1.2)
    scheduler = RQScheduler([queue], connection=connection, interval=1)
    scheduler.acquire_locks()
    try:
        scheduler.enqueue_scheduled_jobs()
    finally:
        scheduler.release_locks()
    SimpleWorker([queue], connection=connection).work(burst=True)
    job.refresh()
    assert job.return_value() == "scheduled"
