import csv
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

SCRIPT = Path(__file__).parents[1] / "taxi_history.py"


class TaxiHistoryTest(unittest.TestCase):
    def test_years_with_different_types_become_one_clean_table(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            good = {"PULocationID": 1, "payment_type": 1, "trip_distance": 2.0, "tip_amount": 1.5, "total_amount": 12.0}
            rows = {
                2011: [{**good, "tpep_pickup_datetime": "2011-01-05 08:00"}, {**good, "tpep_pickup_datetime": "2009-01-05 08:00"}],
                2024: [{**good, "tpep_pickup_datetime": "2024-01-05 23:00", "payment_type": 2, "tip_amount": 0.0, "PULocationID": 999},
                       {**good, "tpep_pickup_datetime": "2024-01-05 23:00", "total_amount": 900000.0}],
            }
            for year, items in rows.items():
                frame = pd.DataFrame(items)
                frame["tpep_pickup_datetime"] = pd.to_datetime(frame["tpep_pickup_datetime"]).astype("datetime64[us]")
                if year == 2011:
                    frame["payment_type"] = frame["payment_type"].astype("float64")
                (folder / str(year)).mkdir()
                frame.to_parquet(folder / str(year) / f"yellow_tripdata_{year}-01.parquet")
            (folder / "zones.csv").write_text('"LocationID","Borough"\n1,"Queens"\n')
            done = subprocess.run([sys.executable, str(SCRIPT), "--input", str(folder), "--zones", str(folder / "zones.csv"),
                                   "--output", str(folder / "out")], capture_output=True, text=True, check=True)
            self.assertIn('"trips": 4, "kept": 2, "revenue": 24, "rows": 2', done.stdout)
            with next((folder / "out").glob("*.csv")).open() as file:
                table = list(csv.DictReader(file))
        self.assertEqual([(r["Month"], r["Borough"], r["Time of day"], r["Payment"], r["Trips"]) for r in table],
                         [("2011-01-01", "Queens", "Morning (6-12)", "Card", "1"), ("2024-01-01", "Unknown", "Evening (18-24)", "Cash", "1")])


if __name__ == "__main__":
    unittest.main()
