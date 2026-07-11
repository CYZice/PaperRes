import os

from rq import SimpleWorker, Worker
import redis

from app.core.config import get_settings


if __name__ == "__main__":
    settings = get_settings()
    settings.validate_runtime_config()
    # RQ's fork- and spawn-based workers both rely on POSIX wait APIs. Windows runs jobs inline.
    worker = SimpleWorker if os.name == "nt" else Worker
    worker(["literature"], connection=redis.Redis.from_url(settings.redis_url)).work()
