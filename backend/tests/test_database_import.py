"""Importing a database table, such as the daily totals the Spark job writes."""

import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from sqlalchemy import Column, Date, Integer, MetaData, Numeric, Table, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.database import Base
from app.models import User
from app.schemas import DatabaseImportRequest


class DatabaseImportTest(unittest.TestCase):
    def test_dates_and_decimals_can_be_saved(self):
        source = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        daily = Table("tlc_daily", MetaData(), Column("pickup_date", Date), Column("trip_count", Integer),
                      Column("avg_total_amount", Numeric(10, 2)))
        daily.create(source)
        with source.begin() as connection:
            connection.execute(daily.insert(), [
                {"pickup_date": date(2024, 1, day), "trip_count": 100 + day, "avg_total_amount": Decimal("26.50")}
                for day in (1, 2, 3)
            ])
        app_db = create_engine("sqlite://")
        Base.metadata.create_all(app_db)
        with tempfile.TemporaryDirectory() as folder, Session(app_db) as db, \
                mock.patch.object(main, "create_source_engine", return_value=source), \
                mock.patch.object(main.settings, "upload_dir", Path(folder)):
            user = User(email="a@example.com", password_hash="x")
            db.add(user)
            db.commit()
            dataset = main._import_table(
                DatabaseImportRequest(database_url="postgresql://x", schema_name="main", table_name="tlc_daily"),
                make_url("postgresql://localhost/x"), db, user)
            self.assertEqual(dataset.row_count, 3)
            self.assertIn("2024-01-01", json.dumps(dataset.profile))


if __name__ == "__main__":
    unittest.main()
