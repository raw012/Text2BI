"""Progress of AI runs, and the queue that hands them to workers.

Without REDIS_URL everything stays in this process. With it, progress and jobs live in Redis,
so the API can restart and separate workers can do the work.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from copy import deepcopy
from datetime import UTC, datetime
from functools import lru_cache
from threading import Event, RLock, Thread
from typing import Any
from uuid import uuid4

import redis
import redis.asyncio
from redis.backoff import ExponentialBackoff
from redis.exceptions import RedisError, ResponseError
from redis.retry import Retry

from ..config import settings

log = logging.getLogger("text2bi")
FINISHED = {"completed", "failed"}
KEEP_SECONDS = 24 * 3600
PING_SECONDS = 10
JOBS, WORKERS = "text2bi:jobs", "workers"
MAX_TRIES = 3

_runs: dict[str, dict[str, Any]] = {}
_owners: dict[str, int] = {}
_lock = RLock()

# A finished run never changes again, even if a slow worker reports late.
_UPDATE = """
local status = redis.call('HGET', KEYS[1], 'status')
if not status or status == '"completed"' or status == '"failed"' then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV))
redis.call('PUBLISH', KEYS[1], '1')
return 1
"""


@lru_cache(maxsize=1)
def _redis() -> redis.Redis:
    return redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=5,
                                socket_timeout=15, retry=Retry(ExponentialBackoff(cap=1), 3))


def shared_count(key: str, seconds: int) -> int:
    """How often this happened lately, on all machines together."""
    with _redis().pipeline() as pipe:
        pipe.zremrangebyscore(key, 0, time.time() - seconds)
        pipe.zcard(key)
        return pipe.execute()[1]


def shared_add(key: str, seconds: int) -> None:
    with _redis().pipeline() as pipe:
        pipe.zadd(key, {uuid4().hex: time.time()})
        pipe.expire(key, seconds)
        pipe.execute()


def _key(run_id: str) -> str:
    return f"text2bi:run:{run_id}"


def _pack(values: dict[str, Any]) -> dict[str, str]:
    return {name: json.dumps(value) for name, value in values.items()}


def _unpack(values: dict[str, str], owner_id: int) -> dict[str, Any] | None:
    record = {name: json.loads(value) for name, value in values.items()}
    return record if record.pop("owner_id", None) == owner_id else None


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ------------------------------------------------------------------ progress


def create_workflow_run(kind: str, owner_id: int) -> dict[str, Any]:
    run_id = uuid4().hex
    record = {
        "run_id": run_id,
        "kind": kind,
        "status": "queued",
        "node": "queued",
        "stage": "Preparing workflow",
        "message": "Your request has been queued.",
        "progress": 1,
        "iteration": 0,
        "max_iterations": 5,
        "result": None,
        "error": None,
        "created_at": _now(),
        "updated_at": _now(),
    }
    if settings.redis_url:
        with _redis().pipeline() as pipe:
            pipe.hset(_key(run_id), mapping=_pack({**record, "owner_id": owner_id}))
            pipe.expire(_key(run_id), KEEP_SECONDS)
            pipe.execute()
        return record
    with _lock:
        _runs[run_id] = record
        _owners[run_id] = owner_id
    return deepcopy(record)


def update_workflow_run(run_id: str | None, **changes: Any) -> None:
    if not run_id:
        return
    changes["updated_at"] = _now()
    if settings.redis_url:
        try:
            _redis().eval(_UPDATE, 1, _key(run_id), *[part for item in _pack(changes).items() for part in item])
        except RedisError:  # losing a progress message must not stop the work itself
            log.warning("progress could not be saved")
        return
    with _lock:
        record = _runs.get(run_id)
        if record and record["status"] not in FINISHED:
            record.update(changes)


def get_workflow_run(run_id: str, owner_id: int) -> dict[str, Any] | None:
    if settings.redis_url:
        values = _redis().hgetall(_key(run_id))
        return _unpack(values, owner_id) if values else None
    with _lock:
        record = _runs.get(run_id) if _owners.get(run_id) == owner_id else None
        return deepcopy(record) if record else None


def fail_workflow_run(run_id: str, error: str) -> None:
    update_workflow_run(
        run_id,
        status="failed",
        node="failed",
        stage="Workflow stopped",
        message="The workflow could not be completed.",
        error=error,
    )


async def watch_workflow_run(run_id: str, owner_id: int, seconds: float) -> AsyncIterator[dict[str, Any] | None]:
    """Yield the run now and after every change, and None now and then to show the line is alive."""
    source = _watch_redis if settings.redis_url else _watch_memory
    seen, quiet_since, stop = None, time.monotonic(), time.monotonic() + seconds
    async for record in source(run_id, owner_id):
        if record is None:
            return
        if record["updated_at"] != seen:
            seen, quiet_since = record["updated_at"], time.monotonic()
            yield record
            if record["status"] in FINISHED:
                return
        elif time.monotonic() - quiet_since >= PING_SECONDS:
            quiet_since = time.monotonic()
            yield None
        if time.monotonic() >= stop:
            return


async def _watch_memory(run_id: str, owner_id: int) -> AsyncIterator[dict[str, Any] | None]:
    while True:
        yield get_workflow_run(run_id, owner_id)
        await asyncio.sleep(0.2)


async def _watch_redis(run_id: str, owner_id: int) -> AsyncIterator[dict[str, Any] | None]:
    async with redis.asyncio.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=5) as client:
        async with client.pubsub(ignore_subscribe_messages=True) as changes:
            await changes.subscribe(_key(run_id))  # first listen, then read, so no change is missed
            while True:
                values = await client.hgetall(_key(run_id))
                yield _unpack(values, owner_id) if values else None
                await changes.get_message(timeout=PING_SECONDS / 2)


# ------------------------------------------------------------------ jobs


def add_job(run_id: str, owner_id: int, kind: str, arguments: list) -> None:
    _redis().xadd(JOBS, {"run_id": run_id, "owner_id": owner_id, "kind": kind, "arguments": json.dumps(arguments)})


def prepare_queue() -> None:
    try:
        _redis().xgroup_create(JOBS, WORKERS, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):  # the group already exists
            raise


def _keep(job_id: str, worker: str, done: Event) -> None:
    """Tell Redis this worker is still alive, so nobody else takes the job."""
    while not done.wait(settings.job_stale_seconds / 6):
        try:
            held = _redis().xpending_range(JOBS, WORKERS, job_id, job_id, 1)
            if not held or held[0]["consumer"] != worker:
                return
            _redis().xclaim(JOBS, WORKERS, worker, 0, [job_id], justid=True)
        except RedisError:
            log.warning("the queue could not be reached")


def work_once(worker: str, run_job, wait_ms: int = 2000) -> bool:
    """Do one job: first one left behind by a worker that died, otherwise a new one."""
    client = _redis()
    left = client.xautoclaim(JOBS, WORKERS, worker, settings.job_stale_seconds * 1000, count=1)[1]
    found = left or [job for _, jobs in client.xreadgroup(WORKERS, worker, {JOBS: ">"}, count=1, block=wait_ms) or [] for job in jobs]
    if not found:
        return False
    job_id, job = found[0]
    run_id, done = job["run_id"], Event()
    held = client.xpending_range(JOBS, WORKERS, job_id, job_id, 1)
    if held and held[0]["times_delivered"] > MAX_TRIES:
        fail_workflow_run(run_id, "The dashboard could not be finished. Please try again.")
    else:
        if left:
            log.warning("taking over a job left by another worker")
        Thread(target=_keep, args=(job_id, worker, done), daemon=True).start()
        try:
            run_job(job["kind"], run_id, int(job["owner_id"]), json.loads(job["arguments"]))
        except Exception:
            log.exception("job failed")
            fail_workflow_run(run_id, "The dashboard could not be finished. Please try again.")
        finally:
            done.set()
    # Cross the job off only when its ending was saved; otherwise it is tried again.
    status = client.hget(_key(run_id), "status")
    if status is None or json.loads(status) in FINISHED:
        client.xack(JOBS, WORKERS, job_id)
        client.xdel(JOBS, job_id)
    return True
