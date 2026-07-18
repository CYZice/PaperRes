import argparse
import os

import redis
from rq import SimpleWorker, Worker

from app.core.config import get_settings
from app.services.task_queue import (
    INGEST_QUEUE,
    INTERACTIVE_QUEUE,
    MAINTENANCE_QUEUE,
    REMOTE_IMPORT_QUEUE,
    ensure_maintenance_jobs,
)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--role",
        choices=("interactive", "ingest", "maintenance", "remote", "all"),
        default="all",
    )
    args = parser.parse_args()
    settings = get_settings()
    settings.validate_runtime_config()
    # RQ's fork- and spawn-based workers both rely on POSIX wait APIs. Windows runs jobs inline.
    worker = SimpleWorker if os.name == "nt" else Worker
    queues = {
        "interactive": [INTERACTIVE_QUEUE],
        "ingest": [INGEST_QUEUE],
        "maintenance": [MAINTENANCE_QUEUE],
        "remote": [REMOTE_IMPORT_QUEUE],
        "all": [
            INTERACTIVE_QUEUE,
            INGEST_QUEUE,
            MAINTENANCE_QUEUE,
            REMOTE_IMPORT_QUEUE,
        ],
    }[args.role]
    if args.role in {"maintenance", "all"}:
        ensure_maintenance_jobs()
    # Retry jobs use RQ's scheduled registry; at least one worker must promote them.
    worker(queues, connection=redis.Redis.from_url(settings.redis_url)).work(
        with_scheduler=True
    )
