import unittest

import pandas as pd

from app.agent_tools.analysis import analyze_dataset
from app.agent_tools.business import build_business_fallback
from app.agent_tools.dashboard import _title_from_request, build_dashboard_fallback
from app.agent_tools.kpi import calculate_kpis
from app.services.data_service import profile_dataset_tables


class DefaultChartsTest(unittest.TestCase):
    """Dashboards built without an AI key still follow the request."""

    def charts(self, request):
        tables = {"sales": pd.DataFrame({"Region": ["North", "South"] * 10, "Revenue": range(20), "Orders": range(20)})}
        data = analyze_dataset(tables, profile_dataset_tables(tables))
        business = build_business_fallback(request, data)
        board = build_dashboard_fallback(dataset_id=1, request=request, data=data, business=business,
                                         kpi_results=calculate_kpis(business.kpis, tables, data), logo_url=None, preferences=None)
        return [item.query.metric + " " + item.query.aggregation for item in board.components if item.type == "bar"]

    def test_charts_use_the_measure_named_in_the_request(self):
        self.assertEqual(self.charts("Show revenue by region"), ["Revenue sum"])

    def test_charts_count_records_when_no_measure_is_named(self):
        self.assertTrue(self.charts("Show me an overview")[0].endswith("count"))

    def test_title_stops_at_the_first_colon(self):
        self.assertEqual(_title_from_request("Sales overview: show revenue"), "Sales overview")
        self.assertEqual(_title_from_request("Company: Acme\nShow sales"), "Acme")


if __name__ == "__main__":
    unittest.main()
