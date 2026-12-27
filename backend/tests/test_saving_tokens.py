"""Less AI work must not mean wrong results or data shared between accounts."""

import unittest
from pathlib import Path
from unittest import mock

from tests import test_ai_access as ai

from app.agent_tools.business import validate_business_analysis
from app.agent_tools.edits import apply_design_changes, simple_edit
from app.agents import workflow
from app.database import SessionLocal
from app.main import dashboard_workflow  # noqa: F401  (loads the app)
from app.models import DashboardRun, SavedResult
from app.schemas import BusinessAnalysisSpec, DashboardSchema, DataAnalysisSpec, DesignChanges
from app.services import llm_service, saved


class SavingTokensTest(unittest.TestCase):
    client, upload, save, build = ai.AiAccessTest.client, ai.AiAccessTest.upload, ai.AiAccessTest.save, ai.AiAccessTest.build
    setUpClass, tearDownClass = classmethod(ai.AiAccessTest.setUpClass.__func__), classmethod(ai.AiAccessTest.tearDownClass.__func__)

    def setUp(self):
        ai.AiAccessTest.setUp(self)
        with SessionLocal() as db:
            db.query(SavedResult).delete()
            db.commit()
        # A model whose answer is valid but changes nothing it shouldn't.
        self.asked = []

        def answer(skill, task, payload, model):
            self.asked.append(skill)
            if skill == "data_analysis":
                return DataAnalysisSpec.model_validate(payload["deterministic_analysis"])
            return DesignChanges(title="From the AI") if model is DesignChanges else None
        patch = mock.patch.object(workflow, "qwen_structured", side_effect=answer)
        patch.start()
        self.addCleanup(patch.stop)

    def run_to_end(self, client, url, body):
        run = client.post(url, json=body).json()
        for _ in range(200):
            state = client.get(f"/workflow_runs/{run['run_id']}").json()
            if state["status"] in {"completed", "failed"}:
                self.assertEqual(state["status"], "completed", state)
                return state["result"]
            ai.time.sleep(0.05)
        self.fail("the run did not finish")

    def generate(self, client, dataset, request):
        return self.run_to_end(client, "/workflow_runs/generate", {"dataset_id": dataset, "business_request": request})

    def test_the_sample_is_built_once_and_then_reused(self):
        first, second, own = self.client("one"), self.client("two"), self.client("ownkey")
        self.generate(first, first.post("/datasets/sample").json()["id"], saved.SAMPLE_REQUEST)
        self.assertTrue(self.asked)
        self.asked.clear()
        dataset = second.post("/datasets/sample").json()["id"]
        result = self.generate(second, dataset, saved.SAMPLE_REQUEST)
        self.assertEqual(self.asked, [])
        self.assertIn("ready-made", result["ai_note"])
        self.assertEqual(result["dashboard"]["dataset_id"], dataset)
        self.assertEqual(first.get(f"/dashboards/{result['dashboard_id']}").status_code, 404)  # still private
        self.generate(second, dataset, "Orders by channel for the sales team")
        self.assertIn("bi_design", self.asked)  # a changed request uses the AI
        self.asked.clear()
        self.save(own)
        self.generate(own, own.post("/datasets/sample").json()["id"], saved.SAMPLE_REQUEST)
        self.assertIn("bi_design", self.asked)  # an own key is really used

    def test_other_data_never_enters_or_uses_the_shared_example(self):
        client = self.client("fake")
        changed = saved.SAMPLE.read_bytes().replace(b"North", b"Norse", 1) + b"\n"
        dataset = client.post("/upload_dataset", files={"files": ("Sample furniture sales.csv", changed)}).json()["id"]
        self.generate(client, dataset, saved.SAMPLE_REQUEST)
        with SessionLocal() as db:
            self.assertEqual([row.key for row in db.query(SavedResult) if row.key.startswith("sample")], [])

    def test_suggested_request_matches_the_page(self):
        page = (Path(__file__).parents[2] / "frontend/src/App.tsx").read_text()
        self.assertIn(f'setRequest("{saved.SAMPLE_REQUEST}")', page)

    def test_an_analysis_is_reused_only_for_the_same_data(self):
        client = self.client("again")
        dataset = self.upload(client).json()["id"]
        self.generate(client, dataset, "Salary by department")
        self.generate(client, dataset, "Average salary by department")
        self.assertEqual(self.asked.count("data_analysis"), 1)
        other = self.client("stranger")
        self.generate(other, self.upload(other).json()["id"], "Salary by department")
        self.assertEqual(self.asked.count("data_analysis"), 2)  # never taken from another account
        res = client.post(f"/datasets/{dataset}/replace", files={"files": ("new.csv", ai.base.CSV)})
        self.assertEqual(res.status_code, 200, res.text)
        self.generate(client, dataset, "Salary by department")
        self.assertEqual(self.asked.count("data_analysis"), 3)

    def test_an_answer_may_leave_out_empty_lists(self):
        _, _, data = self.sample_board(self.client("lists"))
        self.assertEqual(data.time_capabilities, [])
        sent = llm_service._compact(data.model_dump(mode="json"))
        self.assertNotIn("time_capabilities", sent)
        self.assertEqual(llm_service._parse(sent, DataAnalysisSpec), data)
        self.assertIsNone(llm_service._parse('{"dataset_summary": "x"}', DataAnalysisSpec))  # real gaps still fail

    def test_simple_kpis_are_named_after_their_formula_and_shown_once(self):
        _, _, data = self.sample_board(self.client("names"))
        table = data.table_ids[0]

        def kpi(name, field, aggregation):
            return {"id": name, "name": name, "business_meaning": name, "table_id": table, "field": field,
                    "aggregation": aggregation, "required_fields": [field]}
        spec = BusinessAnalysisSpec.model_validate({
            "audience": "x", "business_objectives": ["x"], "comparison_requirements": [], "business_questions": [], "dashboard_priorities": [],
            "kpis": [kpi("Revenue per Order (derived)", "Revenue", "sum"), kpi("Average Revenue per Order", "Revenue", "avg")]})
        names = [item.name for item in validate_business_analysis(spec, data, saved.SAMPLE_REQUEST).kpis]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), {"Revenue", "Record Count", "Orders", "Average Revenue"})
        data.table_ids.append("other")
        names = [item.name for item in validate_business_analysis(spec, data, saved.SAMPLE_REQUEST).kpis]
        self.assertIn(f"{table}: Revenue", names)  # with several tables, the name says which one

    def sample_board(self, client):
        result = self.generate(client, client.post("/datasets/sample").json()["id"], saved.SAMPLE_REQUEST)
        with SessionLocal() as db:
            run = db.query(DashboardRun).filter(DashboardRun.dashboard_id == result["dashboard_id"]).first()
            return result["dashboard_id"], DashboardSchema.model_validate(result["dashboard"]), DataAnalysisSpec.model_validate(run.data_analysis)

    def test_simple_edits_need_no_ai_and_others_do(self):
        client = self.client("edits")
        board, dashboard, data = self.sample_board(client)
        self.asked.clear()
        for message in ("Make the region chart a pie chart", "Change the theme to green", "Remove the product chart"):
            result = self.run_to_end(client, f"/dashboards/{board}/workflow_runs", {"message": message})
        self.assertEqual(self.asked, [])
        shown = {item["title"]: item["type"] for item in result["dashboard"]["components"]}
        self.assertEqual(shown.get("Revenue by Region"), "pie")
        self.assertNotIn("Revenue by Product", shown)
        self.assertEqual(result["dashboard"]["theme"]["primary"], "#15803D")
        self.run_to_end(client, f"/dashboards/{board}/workflow_runs", {"message": "Make it easier for executives to read"})
        self.assertIn("bi_design", self.asked)
        for certain in ("Change Revenue by Region to a pie chart.", "把region图改成饼图", "删掉product图", "把颜色改成红色", "深色主题", "use dark mode"):
            self.assertIsNotNone(simple_edit(dashboard, certain, data), certain)
        for unsure in ("Make the revenue chart a pie chart", "Make the region chart a line chart", "Remove the weather chart",
                       "Don't remove the region chart", "Make the region chart a pie chart and add profit", "Remove the region chart" + " x" * 100,
                       "Make the region chart a pie chart, not the product chart"):
            self.assertIsNone(simple_edit(dashboard, unsure, data), unsure)

    def test_ai_changes_that_do_not_fit_the_data_are_skipped(self):
        _, dashboard, data = self.sample_board(self.client("checks"))
        chart = next(item for item in dashboard.components if item.type == "bar")
        kpi = next(item for item in dashboard.components if item.type == "kpi")
        table = chart.query.table_id
        changes = DesignChanges.model_validate({
            "theme": {"primary": "#112233", "accent": "red;}</style>", "font_family": "x"},
            "change": [{"id": "nothing", "remove": True}, {"id": kpi.id, "remove": True}, {"id": kpi.id, "title": "Revenue per order"},
                       {"id": chart.id, "title": "Sales by area", "group_by": "Secret", "metric": "Profit"}],
            "add": [{"type": "pie", "title": "Again", "table_id": table, "group_by": "Product", "metric": "Revenue", "aggregation": "sum"},
                    {"type": "bar", "title": "Bad", "table_id": table, "group_by": "Nope", "metric": "Revenue", "aggregation": "sum"},
                    {"type": "bar", "title": "Orders by channel and region (stacked)", "table_id": table, "group_by": "Channel", "metric": "Orders", "aggregation": "sum"}],
            "add_filters": [{"table_id": table, "field": "Nope"}],
        })
        result = apply_design_changes(dashboard, changes, data, {kpi.metric_id})
        self.assertEqual((result.theme["primary"], result.theme["accent"], result.theme["font_family"]),
                         ("#112233", dashboard.theme["accent"], dashboard.theme["font_family"]))
        same = next(item for item in result.components if item.id == chart.id)
        self.assertEqual((same.title, same.query), ("Sales by area", chart.query))
        self.assertEqual(next(item for item in result.components if item.id == kpi.id).title, kpi.title)
        self.assertIn(kpi.id, [item.id for item in result.components])
        titles = [item.title for item in result.components]
        self.assertIn("Orders by Channel", titles)  # the title may only name what is shown
        self.assertEqual(titles.count("Again"), 0)
        self.assertNotIn("Bad", titles)
        self.assertEqual(len(result.filters), len(dashboard.filters))


if __name__ == "__main__":
    unittest.main()
