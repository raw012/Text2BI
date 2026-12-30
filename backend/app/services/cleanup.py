"""Deletes old data from the online demo."""

import logging
import time
from datetime import UTC, datetime, timedelta
from threading import Thread

from ..config import settings
from ..database import SessionLocal
from ..models import AiUsage, Dashboard, DashboardMessage, DashboardRun, Dataset, DatasetVersion, FinishedRun, SavedResult

log = logging.getLogger("text2bi")


def delete_old_data() -> int:
    """Remove data sources older than the limit, everything made from them, and leftover files."""
    now = datetime.now(UTC).replace(tzinfo=None)
    limit = now - timedelta(days=settings.demo_keep_days)
    with SessionLocal() as db:
        datasets = [row.id for row in db.query(Dataset.id).filter(Dataset.created_at < limit)]
        boards = [row.id for row in db.query(Dashboard.id).filter(Dashboard.dataset_id.in_(datasets))]
        for model, column, ids in ((DashboardMessage, DashboardMessage.dashboard_id, boards),
                                   (DashboardRun, DashboardRun.dashboard_id, boards), (Dashboard, Dashboard.id, boards),
                                   (DatasetVersion, DatasetVersion.dataset_id, datasets),
                                   (SavedResult, SavedResult.dataset_id, datasets), (Dataset, Dataset.id, datasets)):
            db.query(model).filter(column.in_(ids)).delete(synchronize_session=False)
        db.query(FinishedRun).filter(FinishedRun.created_at < now - timedelta(days=2)).delete()
        db.query(AiUsage).filter(AiUsage.day < (now - timedelta(days=60)).date().isoformat()).delete()
        db.commit()
    for path in settings.upload_dir.iterdir():
        if path.is_file() and path.name != ".gitkeep" and path.stat().st_mtime < time.time() - (settings.demo_keep_days + 1) * 86400:
            path.unlink(missing_ok=True)
    return len(datasets)


def start_cleanup() -> None:
    if not settings.hosted_demo:
        return

    def loop():
        while True:
            try:
                delete_old_data()
            except Exception:
                log.exception("cleanup failed")
            time.sleep(6 * 3600)

    Thread(target=loop, daemon=True).start()
