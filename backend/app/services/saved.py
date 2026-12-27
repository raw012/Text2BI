"""Results kept so the same AI work is not paid for twice."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from ..database import SessionLocal
from ..models import Dataset, SavedResult
from .data_service import read_dataset_manifest

SAMPLE = Path(__file__).parents[1] / "samples" / "furniture_sales.csv"
SAMPLE_REQUEST = "Furniture sales: show revenue by region, channel and product"


def load(key: str) -> dict | None:
    with SessionLocal() as db:
        record = db.get(SavedResult, key)
        return record.payload if record else None


def store(key: str, payload: dict, dataset_id: int | None = None) -> None:
    with SessionLocal() as db:
        db.merge(SavedResult(key=key, dataset_id=dataset_id, payload=payload,
                             created_at=datetime.now(UTC).replace(tzinfo=None)))
        db.commit()


def analysis_key(dataset_id: int, file_path: str) -> str:
    # Every upload or replacement gets a new file name, so new data never meets an old analysis.
    return f"analysis:{dataset_id}:{Path(file_path).name}"


def sample_key(dataset: Dataset, request: str, logo_url: str | None) -> str | None:
    """A key shared by all accounts, but only for our own untouched sample and its suggested request."""
    if logo_url or " ".join(request.split()) != SAMPLE_REQUEST:
        return None
    try:
        tables = read_dataset_manifest(dataset.file_path)
        same = len(tables) == 1 and Path(tables[0]["path"]).read_bytes() == SAMPLE.read_bytes()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not same:
        return None
    return "sample2:" + hashlib.sha256(json.dumps(dataset.profile, sort_keys=True, default=str).encode()).hexdigest()
