"""Live progress and the job queue. The queue tests need a throwaway Redis in REDIS_TEST_URL."""

import json
import os
import time
import unittest
from unittest import mock

from tests import test_security  # sets up the test database first
from app import main, security
from app.database import SessionLocal
from app.models import Dashboard, FinishedRun, User
from app.services import workflow_progress as progress

REDIS = os.getenv("REDIS_TEST_URL")


def events(client, run_id):
    text = client.get(f"/workflow_runs/{run_id}/events").text
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ") and line != "data: {}"]


class LiveProgressTest(unittest.TestCase):
    """Runs in this process, as without Redis."""

    setUp = test_security.SecurityTest.setUp
    client = test_security.SecurityTest.client
    upload = test_security.SecurityTest.upload

    def start(self, client, request="Total salary by department"):
        dataset = self.upload(client).json()["id"]
        res = client.post("/workflow_runs/generate", json={"dataset_id": dataset, "business_request": request})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["run_id"]

    def test_browser_is_told_each_step_and_the_result(self):
        client = self.client("live")
        seen = events(client, self.start(client))
        self.assertGreaterEqual(len({run["node"] for run in seen}), 2)
        self.assertEqual(seen[-1]["status"], "completed", seen[-1])
        self.assertTrue(seen[-1]["result"]["dashboard_id"])
        self.assertNotIn("owner_id", seen[-1])

    def test_progress_is_private(self):
        owner, other = self.client("live"), self.client("other")
        run_id = self.start(owner)
        self.assertEqual(other.get(f"/workflow_runs/{run_id}/events").status_code, 404)
        self.assertEqual(self.client().get(f"/workflow_runs/{run_id}/events").status_code, 401)
        events(owner, run_id)

    def test_too_many_open_pages_are_refused(self):
        client = self.client("live")
        run_id = self.start(client)
        events(client, run_id)
        with SessionLocal() as db:
            user_id = db.query(User).filter(User.email == client.email).one().id
        with mock.patch.dict(main._streams, {user_id: main.MAX_STREAMS}):
            self.assertEqual(client.get(f"/workflow_runs/{run_id}/events").status_code, 429)

    def test_a_finished_run_does_not_change(self):
        run = progress.create_workflow_run("generate", 1)["run_id"]
        progress.update_workflow_run(run, status="completed")
        progress.fail_workflow_run(run, "late")
        self.assertEqual(progress.get_workflow_run(run, 1)["status"], "completed")


@unittest.skipUnless(REDIS, "REDIS_TEST_URL is not set")
class QueueTest(LiveProgressTest):
    """The same promises with Redis, and what happens when a worker dies."""

    def setUp(self):
        super().setUp()
        for name, value in (("redis_url", REDIS), ("job_stale_seconds", 1)):
            patch = mock.patch.object(main.settings, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        progress._redis.cache_clear()
        self.addCleanup(progress._redis.cache_clear)
        progress._redis().delete(progress.JOBS, *progress._redis().scan_iter("text2bi:limit:*"))
        progress.prepare_queue()

    def start(self, client, request="Total salary by department", work=True):
        run_id = super().start(client, request)
        if work:
            self.assertTrue(progress.work_once("w1", main.run_job, 10))
        return run_id

    def waiting(self):
        return progress._redis().xlen(progress.JOBS)

    def test_browser_is_told_each_step_and_the_result(self):
        client = self.client("live")
        run_id = self.start(client, work=False)
        worker = progress.Thread(target=lambda: (time.sleep(0.3), progress.work_once("w1", main.run_job, 10)))
        worker.start()
        seen = events(client, run_id)
        worker.join()
        self.assertGreaterEqual(len({run["node"] for run in seen}), 2)
        self.assertEqual(seen[-1]["status"], "completed", seen[-1])
        self.assertEqual(self.waiting(), 0)

    def test_another_worker_takes_over_after_a_crash(self):
        client = self.client("live")
        run_id = self.start(client, work=False)
        progress._redis().xreadgroup(progress.WORKERS, "dead", {progress.JOBS: ">"}, count=1)  # takes it, then dies
        self.assertFalse(progress.work_once("w2", main.run_job, 10), "a fresh job must stay with its worker")
        time.sleep(1.1)
        self.assertTrue(progress.work_once("w2", main.run_job, 10))
        self.assertEqual(client.get(f"/workflow_runs/{run_id}").json()["status"], "completed")

    def test_a_slow_worker_keeps_its_job(self):
        run_id = self.start(self.client("live"), work=False)
        taken = []

        def slow(*_):
            time.sleep(1.6)
            taken.append(progress.work_once("w2", main.run_job, 10))
            progress.update_workflow_run(run_id, status="completed")

        progress.work_once("w1", slow, 10)
        self.assertEqual(taken, [False])

    def test_doing_a_job_twice_makes_one_dashboard(self):
        client = self.client("live")
        run_id = self.start(client)
        done = client.get(f"/workflow_runs/{run_id}").json()
        with SessionLocal() as db:
            before = db.query(Dashboard).count()
            owner = db.get(Dashboard, done["result"]["dashboard_id"]).owner_id
        progress._redis().hset(progress._key(run_id), "status", '"running"')  # as if it died just before reporting
        progress.add_job(run_id, owner, "generate", [{"dataset_id": 0, "business_request": "x"}])
        progress.work_once("w2", main.run_job, 10)
        again = client.get(f"/workflow_runs/{run_id}").json()
        self.assertEqual((again["status"], again["result"]["dashboard_id"]), ("completed", done["result"]["dashboard_id"]))
        with SessionLocal() as db:
            self.assertEqual(db.query(Dashboard).count(), before)
            self.assertEqual(db.query(FinishedRun).filter(FinishedRun.run_id == run_id).count(), 1)

    def test_a_job_that_keeps_crashing_is_given_up(self):
        client = self.client("live")
        run_id = self.start(client, work=False)
        job = progress._redis().xreadgroup(progress.WORKERS, "dead", {progress.JOBS: ">"}, count=1)[0][1][0][0]
        progress._redis().xclaim(progress.JOBS, progress.WORKERS, "dead", 0, [job], idle=5000, retrycount=progress.MAX_TRIES)
        progress.work_once("w2", main.run_job, 10)
        self.assertEqual(client.get(f"/workflow_runs/{run_id}").json()["status"], "failed")
        self.assertEqual(self.waiting(), 0)

    def test_password_guesses_are_counted_on_all_machines_together(self):
        victim = self.client("live").email
        for _ in range(security.login_pair.limit):
            self.assertEqual(self.client().post("/auth/login", json={"email": victim, "password": "wrong"}).status_code, 401)
            security.login_pair.events.clear()  # the next guess reaches another machine
        self.assertEqual(self.client().post("/auth/login", json={"email": victim, "password": "wrong"}).status_code, 429)
        names = " ".join(progress._redis().scan_iter("text2bi:limit:*"))
        self.assertNotIn(victim, names)

    def test_without_redis_people_get_a_clear_answer(self):
        client = self.client("live")
        dataset = self.upload(client).json()["id"]
        with mock.patch.object(main.settings, "redis_url", "redis://127.0.0.1:9/0"):
            progress._redis.cache_clear()
            res = client.post("/workflow_runs/generate", json={"dataset_id": dataset, "business_request": "Total salary"})
        progress._redis.cache_clear()
        self.assertEqual(res.status_code, 503)
        self.assertNotIn("127.0.0.1", res.text)


if __name__ == "__main__":
    unittest.main()
