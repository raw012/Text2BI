"""Runs AI jobs from the Redis queue: python -m app.worker"""

import logging
import os
import socket
import time
from threading import Thread

from redis.exceptions import RedisError

from .config import settings
from .main import run_job
from .services.workflow_progress import prepare_queue, work_once

log = logging.getLogger("text2bi")


def _loop(name: str) -> None:
    ready = False
    while True:
        try:
            if not ready:
                prepare_queue()
                ready = True
            work_once(name, run_job)
        except RedisError as exc:
            log.warning("waiting for Redis: %s", type(exc).__name__)
            ready = False
            time.sleep(2)
        except Exception:
            log.exception("worker error")
            time.sleep(2)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not settings.redis_url:
        raise SystemExit("Set REDIS_URL to use a worker.")
    name = f"{socket.gethostname()}-{os.getpid()}"
    threads = [Thread(target=_loop, args=(f"{name}-{slot}",)) for slot in range(settings.max_parallel_runs)]
    for thread in threads:
        thread.start()
    log.info("worker ready")
    for thread in threads:
        thread.join()


if __name__ == "__main__":
    main()
