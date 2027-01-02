"""The one-page answer: the AI chooses words and columns, and only the data gives numbers."""

import json
import shutil
import subprocess
import unittest
from unittest import mock

import httpx
import pandas as pd

from tests import test_saving_tokens as base

from app.agent_tools.answer import PAGES, check_plan, page_data, render_answer
from app.agents import workflow
from app.schemas import AnswerPlan, KPIDefinition
from app.services import ai_access, llm_service


def trips():
    """Two airports pay double at night, and weekend mornings pay more than weekday mornings."""
    rows = []
    for year in (2022, 2023, 2024):
        for month in ("01 Jan", "02 Feb"):
            if year == 2024 and month == "02 Feb":
                continue  # the latest year has only started
            for area, count in (("JFK Airport", 50), ("LaGuardia Airport", 50), ("Manhattan", 900)):
                for day in ("Weekday", "Weekend"):
                    for hours in ("00-06 h", "06-12 h", "12-18 h", "18-24 h"):
                        rate = 80 if area != "Manhattan" else 60
                        rate *= 2 if area != "Manhattan" and hours == "00-06 h" else 1
                        rate *= 1.5 if day == "Weekend" and hours == "06-12 h" else 1
                        rate *= 0.9 if hours == "12-18 h" else 1
                        rows.append([year, month, area, day, hours, count, count * rate / 4, count / 4])
    return pd.DataFrame(rows, columns=["Year", "Month", "Area", "Day", "Time", "Trips", "Earnings", "Hours"])


PLAN = dict(
    question="Where should a taxi fleet send its cars?", emphasis="send its cars?", table_id="t", measure="Earnings", divide_by="Hours",
    measure_name="Earnings per hour", unit="$", per="an hour", volume="Trips", volume_name="Trips", where="Area", when="Time", year="Year", month="Month",
    split="Day", labels={"JFK Airport": "JFK", "LaGuardia Airport": "LaGuardia", "Nowhere": "x"},
    groups=[{"name": "Airports", "values": ["JFK Airport", "LaGuardia Airport"]}],
    say_best="Send extra cars to {place}", say_most="Keep most cars in {place}", say_split="Start {split} shifts early", say_low="Plan breaks",
)


class AnswerPageTest(unittest.TestCase):
    def setUp(self):
        self.tables = {"t": trips()}

    def plan(self, **changes):
        return check_plan(AnswerPlan(**{**PLAN, **changes}), self.tables)

    def view(self, plan, year, other, split=-1):
        if not shutil.which("node"):
            self.skipTest("Node is not installed")
        code = f"const {{answer}}=require({json.dumps(str(PAGES / 'answer.js'))});let s='';process.stdin.on('data',d=>s+=d).on('end',()=>{{const v=answer(JSON.parse(s)).view({year},{other},{split});v.group=[...v.group];console.log(JSON.stringify(v))}})"
        done = subprocess.run(["node", "-e", code], input=json.dumps(page_data(plan, self.tables)), capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def test_the_numbers_match_a_direct_calculation(self):
        view, data = self.view(self.plan(), 2, 1), trips()
        now = data[data.Year == 2024]
        air, night = now[now.Area.str.contains("Airport")], now.Time == "00-06 h"
        rate = lambda rows: rows.Earnings.sum() / rows.Hours.sum()  # noqa: E731
        best, most, split, low = view["insights"]
        self.assertEqual((best["value"], best["text"], best["time"]), (f"${rate(air[night]):.0f}", "Send extra cars to JFK and LaGuardia", "from midnight to 6 am"))
        self.assertEqual(best["note"], f"{rate(air[night]) / rate(now[(now.Area == 'Manhattan') & night]) - 1:.0%} more than Manhattan")
        self.assertEqual((most["value"], most["note"]), ("90%", "Airports: 10% of trips"))
        self.assertEqual((split["text"], split["time"], split["note"]), ("Start weekend shifts early", "from 6 am to noon", "50% more than weekdays"))
        self.assertEqual((low["text"], low["time"]), ("Plan breaks", "from noon to 6 pm"))
        self.assertEqual([item["name"] for item in view["kpis"]], ["Earnings per hour", "Airports: earnings per hour", "Trips", "Earnings"])
        # January against January: nothing changed, although 2023 has a month more.
        self.assertEqual([round(item["change"], 6) for item in view["kpis"]], [0, 0, 0, 0])

    def test_every_filter_gives_a_page(self):
        plan = self.plan()
        for year in range(3):
            for split in (-1, 0, 1):
                view = self.view(plan, year, (year + 1) % 3, split)
                self.assertEqual(len(view["kpis"]), 4)
                self.assertGreaterEqual(len(view["insights"]), 3)
                self.assertNotIn("NaN", json.dumps(view))

    def test_the_ai_cannot_put_numbers_or_unknown_places_on_the_page(self):
        plan = self.plan(question="Why earn $999 an hour?", say_best="Earn 400 more in {place}", say_low="<b>stop</b>", groups=[{"name": "Best", "values": ["Mars", "JFK Airport"]}])
        self.assertEqual(plan.question, "Where is Earnings per hour highest?")
        self.assertEqual((plan.say_best, plan.say_low, plan.groups), ("Highest in {place}", "The lowest level is", []))
        self.assertNotIn("Nowhere", plan.labels)
        self.assertEqual(self.plan(say_most="Keep full fleet in {place}").say_most, "Keep most of the fleet in {place}")
        for wrong in ({"measure": "Profit"}, {"divide_by": "Area"}, {"where": "Nope"}, {"table_id": "other"}, {"when": "Area"}):
            self.assertIsNone(self.plan(**wrong), wrong)

    def test_long_names_are_joined_once(self):
        view = self.view(self.plan(labels={}, groups=[]), 2, 1)
        self.assertEqual(view["insights"][0]["text"], "Send extra cars to JFK and LaGuardia airports")
        self.assertEqual(view["lines"]["series"][0]["name"], "Airports")

    def test_a_clear_question_is_kept_and_an_unclear_name_is_not(self):
        asked = "Where should my 3 taxis go?"
        plan = check_plan(AnswerPlan(**{**PLAN, "where": "t.Area", "per": "", "emphasis": "taxis go", "labels": {"JFK Airport": "Airport"}}), self.tables, asked)
        self.assertEqual((plan.question, plan.emphasis, plan.where, plan.per, plan.labels), (asked, "taxis go?", "Area", "an hour", {}))

    def test_names_in_the_data_cannot_become_code(self):
        self.tables["t"]["Area"] = self.tables["t"]["Area"].replace("Manhattan", "</script><script>alert(1)</script>")
        page = render_answer(AnswerPlan(**PLAN), self.tables)
        self.assertEqual(page.count("</script>"), 2)
        self.assertNotIn("<script>alert", page)

    def test_simple_totals_and_real_dates_work_too(self):
        frame = pd.DataFrame({"Region": ["North", "South", "West"] * 40, "Revenue": [5.0, 9.0, 2.0] * 40, "Date": pd.date_range("2023-01-01", periods=120, freq="6D").astype(str)})
        self.tables = {"t": frame}
        plan = check_plan(AnswerPlan(question="Which region sells most?", table_id="t", measure="Revenue", where="Region", when="@weekday", date="Date"), self.tables)
        view = self.view(plan, 0, 1)
        self.assertEqual(view["columns"][0], "Monday")
        self.assertIn("South", view["insights"][0]["text"])


class AwsModelTest(unittest.TestCase):
    def test_calls_are_signed_by_the_machine_and_need_no_key(self):
        request = httpx.Request("POST", "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1/chat/completions", json={}, headers={"Authorization": "Bearer signed"})
        with mock.patch.dict("os.environ", {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"}):
            signed = next(llm_service.AwsSignature().auth_flow(request))
        self.assertTrue(signed.headers["authorization"].startswith("AWS4-HMAC-SHA256"))
        with mock.patch.object(ai_access.settings, "bedrock_model", "a-model"), mock.patch.object(ai_access.settings, "qwen_api_key", None), ai_access.ai_for(0):
            access = ai_access.current.get()
        self.assertTrue(access.signed and access.shared)  # the daily limit applies

    def test_thinking_is_not_mistaken_for_the_answer(self):
        self.assertEqual(llm_service._extract_json('<reasoning>{"a": 1}</reasoning>{"b": 2}'), {"b": 2})

    def test_a_formula_fills_in_what_was_left_out(self):
        kpi = KPIDefinition.model_validate({"id": "x", "name": "x", "business_meaning": "x", "field": None, "aggregation": None,
                                            "formula": {"kind": "aggregate", "numerator": {"table_id": "t", "field": "Fare", "aggregation": "sum"}}})
        self.assertEqual((kpi.table_id, kpi.field, kpi.aggregation, kpi.required_fields), ("t", "Fare", "sum", ["Fare"]))


class AnswerAddressTest(unittest.TestCase):
    client, upload, save, build = base.SavingTokensTest.client, base.SavingTokensTest.upload, base.SavingTokensTest.save, base.SavingTokensTest.build
    setUpClass, tearDownClass = classmethod(base.SavingTokensTest.setUpClass.__func__), classmethod(base.SavingTokensTest.tearDownClass.__func__)
    setUp, run_to_end, generate = base.SavingTokensTest.setUp, base.SavingTokensTest.run_to_end, base.SavingTokensTest.generate

    def test_the_workflow_plans_it_and_only_the_owner_can_open_it(self):
        client, stranger = self.client("fleet"), self.client("other")
        dataset = client.post("/upload_dataset", files={"files": ("t.csv", trips().to_csv(index=False).encode())}).json()["id"]
        answer = workflow.qwen_structured.side_effect

        def planner(skill, task, payload, model):
            if skill == "answer_page":
                self.assertIn("LaGuardia Airport", json.dumps(payload["values"]))
                return AnswerPlan(**PLAN)
            return answer(skill, task, payload, model)
        with mock.patch.object(workflow, "qwen_structured", side_effect=planner):
            result = self.generate(client, dataset, "Taxi earnings by area")
        self.assertEqual(result["dashboard"]["answer"]["question"], PLAN["question"])
        address = f"/dashboards/{result['dashboard_id']}/answer"
        page = client.get(address)
        self.assertEqual(page.status_code, 200)
        policy = page.headers["content-security-policy"]
        self.assertIn("sandbox allow-scripts;", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("script-src 'unsafe", policy)
        self.assertEqual(stranger.get(address).status_code, 404)

    def test_without_ai_the_rules_still_make_a_page(self):
        client = self.client("rules")
        result = self.generate(client, client.post("/datasets/sample").json()["id"], "Revenue by region")
        self.assertEqual(client.get(f"/dashboards/{result['dashboard_id']}/answer").status_code, 200)


if __name__ == "__main__":
    unittest.main()
