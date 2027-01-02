"""The data is measured and explained before any dashboard is planned."""

import unittest

import pandas as pd

from tests import test_saving_tokens as base

from app.agent_tools.analysis import analyze_dataset, validate_data_analysis
from app.services.data_service import describe_columns, profile_dataset_tables


class UnderstandingDataTest(unittest.TestCase):
    frame = pd.DataFrame({
        "trip_id": range(6), "fare": [-5, 10, 12, 14, 500, None], "payment": ["card", "card", "cash", "card", "cash", "card"],
        "pickup_date": ["2024-01-01", "2024-01-02", "2024-02-01", "2024-02-03", "bad", None], "empty": [None] * 6,
    })

    def setUp(self):
        self.tables = {"main": self.frame}
        self.profile = profile_dataset_tables(self.tables)

    def test_every_column_is_measured(self):
        columns = {item.name: item for item in self.profile.column_profiles}
        fare = columns["fare"]
        self.assertEqual((fare.lowest, fare.typical, fare.highest, fare.negative_count, fare.null_count), (-5, 12, 500, 1, 1))
        self.assertEqual([(item.value, item.count) for item in columns["payment"].common_values], [("card", 4), ("cash", 2)])
        self.assertEqual((columns["pickup_date"].lowest, columns["pickup_date"].highest), ("2024-01-01", "2024-02-03"))
        self.assertIsNone(columns["empty"].lowest)
        self.assertEqual(columns["trip_id"].common_values, [])
        text = "\n".join(describe_columns(self.profile.model_dump(mode="json")))
        self.assertIn("-5 to 500, typically 12; 1 below zero", text)
        self.assertIn("most common: card (4), cash (2)", text)

    def test_data_added_before_this_feature_still_works(self):
        old = self.profile.model_dump(mode="json")
        for item in old["column_profiles"]:
            for name in ("lowest", "typical", "highest", "negative_count", "common_values"):
                del item[name]
        self.assertEqual(len(describe_columns(old)), 5)

    def test_the_ai_can_explain_but_not_change_what_was_measured(self):
        profile = self.profile.model_dump(mode="json")
        spec = analyze_dataset(self.tables, profile)
        spec.row_count = 999
        spec.semantic_columns = [item for item in spec.semantic_columns if item.name != "payment"]
        spec.semantic_columns[1].business_meaning = "What the rider paid"
        spec.semantic_columns[1].unique_count = 999
        checked = validate_data_analysis(spec, profile)
        columns = {item.name: item for item in checked.semantic_columns}
        self.assertEqual((checked.row_count, len(columns), columns["fare"].unique_count), (6, 5, 5))
        self.assertEqual(columns["fare"].business_meaning, "What the rider paid")


class UnderstandingPageTest(unittest.TestCase):
    client, upload, save, build = base.SavingTokensTest.client, base.SavingTokensTest.upload, base.SavingTokensTest.save, base.SavingTokensTest.build
    setUpClass, tearDownClass = classmethod(base.SavingTokensTest.setUpClass.__func__), classmethod(base.SavingTokensTest.tearDownClass.__func__)
    setUp, run_to_end, generate = base.SavingTokensTest.setUp, base.SavingTokensTest.run_to_end, base.SavingTokensTest.generate

    def test_only_the_owner_sees_what_the_data_means(self):
        owner, stranger = self.client("one"), self.client("two")
        dataset = owner.post("/datasets/sample").json()["id"]
        path = f"/datasets/{dataset}/understanding"
        self.assertEqual(owner.get(path).json(), {"summary": None, "meanings": []})
        self.generate(owner, dataset, "Revenue by region")
        known = owner.get(path).json()
        self.assertTrue(known["summary"])
        self.assertIn("Revenue", [item["name"] for item in known["meanings"]])
        self.assertEqual(stranger.get(path).status_code, 404)
        self.assertEqual(self.client().get(path).status_code, 401)
