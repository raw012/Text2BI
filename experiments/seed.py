"""Make signed-in test accounts, each with its own data and dashboard. For a temporary installation only."""

import copy
import json
import os
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

os.environ["REDIS_URL"] = ""  # build the first dashboard right here
sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient  # noqa: E402

from app import main, security  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import Dashboard, DashboardRun, Dataset, User, UserSession  # noqa: E402
from app.services.object_storage import materialize, persist_file  # noqa: E402

count = int(os.environ.get("USERS", "1000"))
origin = settings.frontend_origin
with TestClient(main.app, base_url=origin, headers={"Origin": origin}) as first:
    first.post("/auth/register", json={"email": f"load-{secrets.token_hex(6)}@example.com", "password": secrets.token_urlsafe(24)}).raise_for_status()
    dataset_id = first.post("/datasets/sample").raise_for_status().json()["id"]
    made = first.post("/generate_dashboard", json={"dataset_id": dataset_id, "business_request": "Revenue by region"}).raise_for_status().json()

people = []


def own_file(content, mark):
    path = settings.upload_dir / f"dataset-{mark}.json"
    path.write_bytes(content)
    return persist_file(path)


with SessionLocal() as db:
    data, board = db.get(Dataset, dataset_id), db.get(Dashboard, made["dashboard_id"])
    run = db.query(DashboardRun).filter(DashboardRun.dashboard_id == board.id).first()
    copied = ("name", "row_count", "column_count", "profile")
    content = materialize(data.file_path).read_bytes()
    pool = ThreadPoolExecutor(32)
    for start in range(0, count, 500):
        batch = [(User(email=f"load-{secrets.token_hex(8)}@example.com", password_hash="!"), secrets.token_urlsafe(32), secrets.token_hex(8))
                 for _ in range(min(500, count - start))]
        db.add_all([user for user, _, _ in batch])
        db.flush()
        rows = []
        files = list(pool.map(lambda item: own_file(content, item[2]), batch))
        for (user, token, mark), file in zip(batch, files):
            own = Dataset(owner_id=user.id, file_path=file, **{name: getattr(data, name) for name in copied})
            db.add(own)
            db.add(UserSession(token_hash=security._digest(token), user_id=user.id, expires_at=datetime.utcnow() + timedelta(hours=6)))
            rows.append((user, token, mark, own))
        db.flush()
        boards = []
        for user, token, mark, own in rows:
            schema = copy.deepcopy(board.schema)
            schema.update(title=f"Private {mark}", dataset_id=own.id)
            item = Dashboard(owner_id=user.id, dataset_id=own.id, title=schema["title"], business_request="Revenue by region", schema=schema)
            db.add(item)
            boards.append((token, mark, own, item))
        db.flush()
        for token, mark, own, item in boards:
            db.add(DashboardRun(dashboard_id=item.id, data_analysis=run.data_analysis, business_analysis=run.business_analysis,
                                evaluation=run.evaluation, iteration_count=run.iteration_count, status=run.status))
            people.append({"token": token, "mark": mark, "dataset": own.id, "dashboard": item.id})
        db.commit()
path = settings.upload_dir / "load-test.json"
path.write_text(json.dumps(people))
persist_file(path)
print("RESULT " + json.dumps({"accounts": len(people)}))
