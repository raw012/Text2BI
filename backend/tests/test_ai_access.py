"""Negative tests for AI keys, the shared daily allowance and the online demo."""

import io
import json
import logging
import os
import threading
import time
import unittest
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from botocore.exceptions import ClientError, EndpointConnectionError

from tests import test_security as base  # sets up the test database first
from app import security
from app.config import settings
from app.database import SessionLocal
from app.models import AiKey, AiUsage, Dataset, User
from app.schemas import DashboardSchema
from app.services import ai_access, brand_service, cleanup, llm_service

OWN, SHARED = "sk-own-key-0123456789", "sk-shared-key-0123456789"


class Service(BaseHTTPRequestHandler):
    """Stands in for an AI service."""
    calls, status, busy = [], 200, []

    def do_GET(self):
        ok = OWN in str(self.headers)
        self.reply(200 if ok else 401, {"data": [{"id": "models/good-model"}, {"id": "<script>"}]} if ok else {"error": f"bad key {self.headers['Authorization']}"})

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        Service.calls.append(self.headers["Authorization"])
        if Service.busy:
            return self.reply(429, {"error": {"message": "busy"}}, Service.busy.pop(0))
        if Service.status != 200:
            return self.reply(Service.status, {"error": {"message": f"rejected {self.headers['Authorization']}"}})
        self.reply(200, {"id": "1", "object": "chat.completion", "created": 1, "model": "m",
                         "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}],
                         "usage": {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100}})

    def reply(self, status, body, retry_after=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        if retry_after:
            self.send_header("retry-after", retry_after)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class AiAccessTest(unittest.TestCase):
    client, upload = base.SecurityTest.client, base.SecurityTest.upload

    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        base.SecurityTest.setUp(self)
        security.key_checks.events.clear()
        Service.calls, Service.status = [], 200
        with SessionLocal() as db:
            db.query(AiUsage).delete()
            db.commit()
        for patch in (mock.patch.dict(ai_access.PROVIDERS, {"openai": ("OpenAI", self.url)}),
                      mock.patch.multiple(settings, qwen_api_key=SHARED, qwen_base_url=self.url, qwen_vl_model="", shared_daily_tokens=0),
                      mock.patch("app.agents.workflow.capture_dashboard_html", return_value=(None, {}, "skipped"), create=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def save(self, client, **changes):
        return client.put("/ai_settings", json={"provider": "openai", "key": OWN, "model": "good-model", **changes})

    def build(self, client):
        dataset = self.upload(client).json()["id"]
        run = client.post("/workflow_runs/generate", json={"dataset_id": dataset, "business_request": "Show salary by department"}).json()
        for _ in range(200):
            state = client.get(f"/workflow_runs/{run['run_id']}").json()
            if state["status"] in {"completed", "failed"}:
                return state
            time.sleep(0.05)
        self.fail("the run did not finish")

    def used(self):
        with SessionLocal() as db:
            return sum(row.tokens for row in db.query(AiUsage))

    def test_a_saved_key_is_never_shown_or_stored_as_given(self):
        client = self.client("keys")
        self.assertEqual(self.save(client).status_code, 200)
        for text in (self.save(client).text, client.get("/ai_settings").text):
            self.assertNotIn(OWN, text)
        with SessionLocal() as db:
            self.assertNotIn(OWN, "".join(row.secret for row in db.query(AiKey)))
        self.assertEqual(os.stat(settings.ai_key_file).st_mode & 0o077, 0)
        self.assertNotIn(OWN, repr(ai_access.AiAccess("u", "m", None, OWN)))

    def test_accounts_cannot_use_each_others_keys(self):
        owner, other = self.client("owner"), self.client("other")
        self.save(owner)
        self.assertIsNone(other.get("/ai_settings").json()["own"])
        with SessionLocal() as db:
            ids = [db.query(User).filter(User.email == item.email).one().id for item in (owner, other)]
            db.add(AiKey(user_id=ids[1], provider="openai", model="m", secret=db.get(AiKey, ids[0]).secret))
            db.commit()
            self.assertIsNone(ai_access._own_access(db, ids[1]))  # a copied row does not work

    def test_kms_locks_keys_to_their_owner_and_failures_are_safe(self):
        class Kms:
            """Like KMS: unlocks only with the context used for locking."""
            def encrypt(self, KeyId, Plaintext, EncryptionContext):
                return {"CiphertextBlob": json.dumps([KeyId, EncryptionContext, Plaintext[::-1].decode()]).encode()}

            def decrypt(self, KeyId, CiphertextBlob, EncryptionContext):
                key, context, text = json.loads(CiphertextBlob)
                if (key, context) != (KeyId, EncryptionContext):
                    raise ClientError({"Error": {"Code": "InvalidCiphertextException"}}, "Decrypt")
                return {"Plaintext": text[::-1].encode()}

        class Broken:
            def encrypt(self, **_):
                raise EndpointConnectionError(endpoint_url="kms")
            decrypt = encrypt

        client, other = self.client("kms"), self.client("kms2")
        with mock.patch.object(settings, "ai_key_kms", "a-key"), SessionLocal() as db:
            mine, theirs = (db.query(User).filter(User.email == item.email).one().id for item in (client, other))
            with mock.patch.object(ai_access, "_kms", Kms):
                self.assertEqual(self.save(client).status_code, 200)
                sealed = db.get(AiKey, mine).secret
                self.assertTrue(sealed.startswith("kms:"))
                self.assertEqual(ai_access._own_access(db, mine).key, OWN)
                self.assertIsNone(ai_access._unlock(theirs, sealed))
                self.assertIsNone(ai_access._unlock(mine, "kms:broken"))
            with mock.patch.object(ai_access, "_kms", Broken):
                self.assertIsNone(ai_access._own_access(db, mine))
                answer = self.save(other)
                self.assertEqual(answer.status_code, 400)
                self.assertNotIn(OWN, answer.text)
                self.assertIsNone(db.get(AiKey, theirs))
        self.assertIsNone(ai_access._unlock(mine, sealed))  # KMS turned off

    def test_own_key_is_used_and_does_not_touch_the_shared_allowance(self):
        client = self.client("own")
        self.save(client)
        self.assertEqual(self.build(client)["status"], "completed")
        self.assertEqual(set(Service.calls), {f"Bearer {OWN}"})
        self.assertEqual(self.used(), 0)

    def test_shared_key_stops_at_the_daily_limit(self):
        client = self.client("shared")
        with mock.patch.object(settings, "shared_daily_tokens", 150):
            state = self.build(client)
            self.assertEqual(state["status"], "completed")
            self.assertEqual(len(Service.calls), 2)  # 100 + 100 tokens, then no more calls
            self.assertIn("used up", state["result"]["ai_note"])
            self.assertFalse(client.get("/ai_settings").json()["shared_available"])
            self.save(client)
            self.build(client)
            self.assertIn(f"Bearer {OWN}", Service.calls)  # an own key still works

    def test_a_rejected_key_is_explained_without_leaking_it(self):
        client = self.client("bad")
        self.save(client)
        Service.status = 401
        with self.assertLogs(logging.getLogger("text2bi"), "WARNING") as logs:
            state = self.build(client)
        self.assertIn("not accepted", state["result"]["ai_note"])
        self.assertNotIn(OWN, json.dumps(state) + "".join(logs.output))
        res = client.post("/ai_settings/models", json={"provider": "openai", "key": "sk-wrong-key-123"})
        self.assertEqual(res.status_code, 400)
        self.assertNotIn("sk-wrong", res.text)

    def test_a_short_limit_is_waited_out_but_a_daily_one_is_not(self):
        access = ai_access.AiAccess(self.url, "m", None, OWN)
        for busy, answers, waits in ((["7"], True, [8.0]), (["900"], False, []), (["7", "7", "7"], True, [8.0] * 3), (["60"] * 4, False, [61.0] * 2)):
            Service.busy = list(busy)
            with mock.patch.object(llm_service, "usable", return_value=access), mock.patch.object(llm_service.time, "sleep") as sleep:
                self.assertEqual(llm_service._ask([("human", "hi")]) is not None, answers, busy)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], waits)
            Service.busy = []

    def test_smaller_requests_keep_real_values(self):
        sent = json.loads(llm_service._compact({"a": None, "b": [], "zero": 0, "no": False, "rows": [{"x": "", "y": 1}]}))
        self.assertEqual(sent, {"zero": 0, "no": False, "rows": [{"y": 1}]})
        self.assertIn("title", json.loads(llm_service._schema(DashboardSchema))["properties"])

    def test_model_list_and_bad_choices(self):
        client = self.client("choices")
        self.assertEqual(client.post("/ai_settings/models", json={"provider": "openai", "key": OWN}).json(), {"models": ["good-model"]})
        for change in ({"provider": "http://169.254.169.254"}, {"key": "line\r\nbreak-header"}, {"key": "x"}, {"model": "a b"}, {"model": "<b>"}):
            self.assertEqual(self.save(client, **change).status_code, 400, change)
        for name, url in ai_access.PROVIDERS.values():
            self.assertTrue(url.startswith("https://") or name == "OpenAI")

    def test_removing_a_key_deletes_it(self):
        client = self.client("remove")
        self.save(client)
        self.assertIsNone(client.delete("/ai_settings").json()["own"])
        with SessionLocal() as db:
            user = db.query(User).filter(User.email == client.email).one()
            self.assertIsNone(db.get(AiKey, user.id))

    def test_the_demo_refuses_databases_and_lookups_and_limits_storage(self):
        client = self.client("demo")
        with mock.patch.multiple(settings, hosted_demo=True, demo_max_datasets=1, live_connection_secret_prefix="x"):
            url = "postgresql://u:p@example.com/x"
            self.assertEqual(client.post("/connect_database", json={"database_url": url, "table_name": "t"}).status_code, 403)
            self.assertEqual(client.post("/live_connections", json={"name": "n", "database_url": url, "allowed_tables": ["a.b"]}).status_code, 403)
            with mock.patch.object(brand_service, "urlopen") as opened:
                brand_service._download_official_icon("example.com")
                opened.assert_not_called()
            self.assertEqual(client.post("/datasets/sample").status_code, 200)
            self.assertEqual(self.upload(client).status_code, 400)

    def test_old_demo_data_is_deleted(self):
        client = self.client("old")
        keep, old = self.upload(client, "keep.csv").json()["id"], self.upload(client, "old.csv").json()["id"]
        with SessionLocal() as db:
            db.get(Dataset, old).created_at = datetime(2020, 1, 1)
            db.commit()
        cleanup.delete_old_data()
        self.assertEqual([item["id"] for item in client.get("/datasets").json()], [keep])

    def test_a_workbook_that_unpacks_to_a_huge_size_is_refused(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as archive:
            with archive.open("xl/big.xml", "w", force_zip64=True) as file:
                for _ in range(210):
                    file.write(b"0" * 1024 * 1024)
        res = self.upload(self.client("zip"), "bomb.xlsx", content.getvalue())
        self.assertEqual(res.status_code, 400)
        self.assertIn("too large", res.text)

    def test_machines_that_share_a_secret_can_open_the_same_keys(self):
        with mock.patch.object(settings, "ai_key_encryption", "one shared secret"):
            sealed = ai_access._cipher().encrypt(b"1\nkey")
            self.assertEqual(ai_access._cipher().decrypt(sealed), b"1\nkey")
        with mock.patch.object(settings, "ai_key_encryption", "another secret"), self.assertRaises(ai_access.InvalidToken):
            ai_access._cipher().decrypt(sealed)
