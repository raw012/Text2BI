"""Negative tests: each one tries something the API must refuse. Grouped by OWASP Top 10 (2025) category."""

import io
import os
import re
import tempfile
import unittest
from unittest import mock

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/security.db"
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp()
os.environ["QWEN_API_KEY"] = ""
os.environ["AI_KEY_FILE"] = f"{tempfile.mkdtemp()}/ai-key.secret"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app import main, security  # noqa: E402
from app.agent_tools.dashboard import _color  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import Dashboard, Dataset, LiveConnection, User, UserSession  # noqa: E402
from app.services import brand_service  # noqa: E402

PASSWORD = "correct horse battery"
CSV = b"Department,Salary\nSales,10\nLegal,20\nSales,30\n"


def schema(dataset_id, **changes):
    return {"title": "Pay", "description": "", "dataset_id": dataset_id, "components": [], "filters": [],
            "layout": {}, "theme": {}, **changes}


class SecurityTest(unittest.TestCase):
    def setUp(self):
        for limiter in (security.login_pair, security.login_visitor, security.login_account,
                        security.new_accounts, security.ai_runs, security.connections):
            limiter.events.clear()

    def client(self, name=None):
        client = TestClient(main.app, raise_server_exceptions=False, base_url="http://localhost")
        if name:
            client.email = f"{name}-{os.urandom(4).hex()}@example.com"
            res = client.post("/auth/register", json={"email": client.email, "password": PASSWORD})
            self.assertEqual(res.status_code, 201, res.text)
        return client

    def upload(self, client, name="pay.csv", data=CSV):
        return client.post("/upload_dataset", files={"files": (name, io.BytesIO(data))})

    # A01 Broken access control
    def test_every_route_needs_sign_in_except_the_public_ones(self):
        public = {"/health", "/config", "/uploads/{name}", "/auth/login", "/auth/register", "/auth/logout"}
        client, checked = self.client(), 0
        for path, methods in main.app.openapi()["paths"].items():
            for method in methods:
                if path not in public:
                    res = client.request(method.upper(), re.sub(r"\{\w+\}", "1", path))
                    self.assertEqual(res.status_code, 401, f"{method} {path} answered {res.status_code}")
                    checked += 1
        self.assertGreater(checked, 25)

    def test_one_account_cannot_reach_anothers_data(self):
        owner, other = self.client("owner"), self.client("other")
        data = self.upload(owner)
        self.assertEqual(data.status_code, 200, data.text)
        dataset = data.json()["id"]
        with SessionLocal() as db:
            user = db.query(User).filter(User.email == owner.email).one()
            board = Dashboard(owner_id=user.id, dataset_id=dataset, title="Pay", business_request="x", schema=schema(dataset))
            live = LiveConnection(owner_id=user.id, name="db", secret_arn="arn", allowed_tables=["a.b"])
            db.add_all([board, live])
            db.commit()
            board, live, owner_id = board.id, live.id, user.id
        self.assertEqual(owner.get(f"/datasets/{dataset}/preview").status_code, 200)
        self.assertEqual(len(owner.get("/dashboards").json()["dashboards"]), 1)
        self.assertEqual(other.get("/datasets").json(), [])
        self.assertEqual(other.get("/dashboards").json()["dashboards"], [])
        self.assertEqual(other.get("/live_connections").json(), [])
        run = main.create_workflow_run("generate", owner_id)["run_id"]
        attempts = [
            ("GET", f"/datasets/{dataset}", {}), ("GET", f"/datasets/{dataset}/preview", {}),
            ("GET", f"/datasets/{dataset}/versions", {}), ("GET", f"/dashboards/{board}", {}),
            ("GET", f"/dashboards/{board}/messages", {}), ("GET", f"/dashboards/{board}/download", {}),
            ("GET", f"/query?dataset_id={dataset}&metric=Salary", {}),
            ("GET", f"/filter_options?dataset_id={dataset}&field=Department", {}),
            ("GET", f"/workflow_runs/{run}", {}), ("GET", f"/live_connections/{live}/schema", {}),
            ("DELETE", f"/live_connections/{live}", {}),
            ("POST", f"/live_connections/{live}/ask", {"json": {"question": "how many"}}),
            ("POST", f"/datasets/{dataset}/replace", {"files": {"files": ("a.csv", io.BytesIO(CSV))}}),
            ("POST", "/generate_dashboard", {"json": {"dataset_id": dataset, "business_request": "show pay"}}),
            ("POST", "/workflow_runs/generate", {"json": {"dataset_id": dataset, "business_request": "show pay"}}),
            ("POST", f"/dashboards/{board}/workflow_runs", {"json": {"message": "change it"}}),
            ("POST", f"/dashboards/{board}/chat", {"json": {"message": "change it"}}),
            ("POST", "/modify_dashboard", {"json": {"dashboard_id": board, "instruction": "change it"}}),
            ("POST", "/generate_insights", {"json": {"dashboard_id": board}}),
        ]
        for method, url, body in attempts:
            self.assertEqual(other.request(method, url, **body).status_code, 404, f"{method} {url}")

    def test_same_file_name_does_not_touch_another_account(self):
        first, second = self.client("first"), self.client("second")
        a, b = self.upload(first).json()["id"], self.upload(second).json()["id"]
        self.assertNotEqual(a, b)

    # A01 also covers making the server open addresses for an attacker (SSRF)
    def test_database_import_refuses_internal_and_file_addresses(self):
        client = self.client("ssrf")
        for url in ("sqlite:////etc/passwd", "postgresql://u:p@127.0.0.1/x", "postgresql://u:p@localhost/x",
                    "mysql://u:p@10.0.0.5/x", "postgresql://u:p@169.254.169.254/x", "postgresql://u:p@[::1]/x",
                    "postgresql:///x?host=/var/run/postgresql", "postgresql://u:p@example.com/x?hostaddr=127.0.0.1",
                    "mysql://u:p@example.com/x?local_infile=1", "oracle://u:p@example.com/x", "not a url"):
            res = client.post("/connect_database", json={"database_url": url, "table_name": "users"})
            self.assertEqual(res.status_code, 400, url)
            self.assertNotIn("p@", res.text)

    def test_logo_addresses_must_be_our_own(self):
        for url in ("http://169.254.169.254/latest/meta-data", "https://example.com/uploads/logo.png",
                    "file:///etc/passwd", "javascript:alert(1)", "data:text/html,x"):
            with self.assertRaises(ValueError, msg=url):
                security.own_logo(url)

    def test_icon_download_does_not_follow_a_redirect_inside(self):
        handler = brand_service._PublicRedirects()
        for url in ("https://127.0.0.1/", "https://localhost/", "http://example.com/", "https://169.254.169.254/"):
            self.assertIsNone(handler.redirect_request(mock.Mock(), None, 302, "", {}, url), url)

    # A02 Security misconfiguration
    def test_headers_docs_and_other_sites(self):
        client = self.client()
        self.assertEqual(client.get("/health").headers["x-content-type-options"], "nosniff")
        for url in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(client.get(url).status_code, 404)
        self.assertNotIn("access-control-allow-origin", client.get("/health", headers={"Origin": "https://evil.example"}).headers)

    def test_changes_from_another_site_are_refused(self):
        client = self.client("csrf")
        res = client.post("/upload_dataset", headers={"Origin": "https://evil.example"}, files={"files": ("a.csv", io.BytesIO(CSV))})
        self.assertEqual(res.status_code, 403)

    # A04 Cryptographic failures
    def test_passwords_and_sessions_are_not_stored_as_given(self):
        client = self.client("hash")
        token = client.cookies[security.COOKIE]
        with SessionLocal() as db:
            self.assertTrue(db.query(User).filter(User.email == client.email).one().password_hash.startswith("600000$"))
            self.assertNotIn(token, [row.token_hash for row in db.query(UserSession)])

    def test_session_cookie_is_hidden_from_scripts(self):
        res = self.client().post("/auth/register", json={"email": f"c{os.urandom(4).hex()}@example.com", "password": PASSWORD})
        cookie = res.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)

    # A05 Injection
    def test_colours_cannot_carry_markup(self):
        for value in ("red}</style><script>alert(1)</script>", "#fff;x", "url(http://x)", None):
            self.assertEqual(_color(value, "#111827"), "#111827")
        self.assertEqual(_color("#00ADEF", "#111827"), "#00ADEF")

    def test_exported_page_escapes_titles(self):
        client = self.client("xss")
        dataset = self.upload(client).json()["id"]
        with SessionLocal() as db:
            user = db.query(User).filter(User.email == client.email).one()
            board = Dashboard(owner_id=user.id, dataset_id=dataset, title="x", business_request="x",
                              schema=schema(dataset, title="<script>alert(1)</script>", theme={"primary": "</style><script>alert(2)</script>"}))
            db.add(board)
            db.commit()
            page = client.get(f"/dashboards/{board.id}/download")
        self.assertEqual(page.status_code, 200, page.text[:300])
        self.assertNotIn("<script>alert", page.text)

    # A07 Authentication failures
    def test_guessing_a_password_is_cut_off(self):
        client = self.client("target")
        codes = [client.post("/auth/login", json={"email": client.email, "password": f"guess {i}"}).status_code for i in range(9)]
        self.assertEqual(codes, [401] * 8 + [429])

    def test_weak_passwords_bad_sessions_and_signed_out_sessions(self):
        client = self.client()
        self.assertEqual(client.post("/auth/register", json={"email": "w@example.com", "password": "short"}).status_code, 400)
        self.assertEqual(client.post("/auth/register", json={"email": "w@example.com", "password": "x" * 257}).status_code, 422)
        self.assertEqual(client.get("/datasets", cookies={security.COOKIE: "made-up"}).status_code, 401)
        member = self.client("leaver")
        token = member.cookies[security.COOKIE]
        self.assertEqual(member.post("/auth/logout").status_code, 204)
        self.assertEqual(self.client().get("/datasets", cookies={security.COOKIE: token}).status_code, 401)

    def test_sign_up_can_be_turned_off(self):
        with mock.patch.object(security.settings, "allow_signup", False):
            res = self.client().post("/auth/register", json={"email": "late@example.com", "password": PASSWORD})
        self.assertEqual(res.status_code, 403)

    # Uploads and A10 Mishandling of exceptional conditions
    def test_bad_files_are_refused_without_details(self):
        client = self.client("files")
        self.assertEqual(self.upload(client, "run.sh", b"x").status_code, 400)
        broken = self.upload(client, "book.xlsx", b"not a workbook")
        self.assertEqual(broken.status_code, 400)
        self.assertNotRegex(broken.text, r"zip|Traceback|/tmp|openpyxl")
        many = client.post("/upload_dataset", files=[("files", (f"{i}.csv", io.BytesIO(CSV))) for i in range(11)])
        self.assertEqual(many.status_code, 400)
        with mock.patch.object(main.settings, "max_upload_mb", 0):
            self.assertEqual(self.upload(client).status_code, 413)

    def test_logos_are_redrawn_and_svg_is_refused(self):
        client = self.client("logo")
        svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
        self.assertEqual(client.post("/upload_logo", files={"file": ("a.svg", io.BytesIO(svg))}).status_code, 400)
        self.assertEqual(client.post("/upload_logo", files={"file": ("a.png", io.BytesIO(svg))}).status_code, 400)
        picture = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(picture, "PNG")
        res = client.post("/upload_logo", files={"file": ("a.png", io.BytesIO(picture.getvalue() + b"<script>"))})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn(b"<script>", client.get("/uploads/" + res.json()["logo_url"].split("/")[-1]).content)

    def test_owner_can_still_build_a_dashboard(self):
        client = self.client("builder")
        dataset = self.upload(client).json()["id"]
        with mock.patch("app.agents.workflow.capture_dashboard_html", return_value=(None, {}, "skipped"), create=True):
            res = client.post("/generate_dashboard", json={"dataset_id": dataset, "business_request": "Show salary by department"})
        self.assertEqual(res.status_code, 200, res.text[:300])
        board = res.json()["dashboard_id"]
        self.assertEqual(client.get(f"/dashboards/{board}").status_code, 200)
        self.assertEqual(client.get(f"/dashboards/{board}/download").status_code, 200)

    def test_ai_runs_are_limited(self):
        client = self.client("limit")
        dataset = self.upload(client).json()["id"]
        with mock.patch.object(security.ai_runs, "limit", 0):
            res = client.post("/workflow_runs/generate", json={"dataset_id": dataset, "business_request": "show pay"})
        self.assertEqual(res.status_code, 429)


if __name__ == "__main__":
    unittest.main()
