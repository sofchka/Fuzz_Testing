import unittest

from demo_report import build_demo
from html_report import render_html


class DemoDashboardTests(unittest.TestCase):
    def test_history_produces_four_line_charts_and_regressions(self):
        report = build_demo()
        self.assertEqual(len(report["upcoming_requests"]["samples"]), 12)
        self.assertTrue(report["regression"]["regressions"])
        self.assertTrue(report["regression"]["improvements"])
        page = render_html(report, "demo.json")
        self.assertEqual(page.count('class="chart-svg"'), 4)
        self.assertGreaterEqual(page.count('<path d="M '), 8)
        self.assertNotIn("No telemetry recorded yet", page)
        self.assertIn("DEMO", page)

    def test_window_and_mode(self):
        report = build_demo("write", 5)
        self.assertEqual(report["mode"], "write")
        self.assertEqual(len(report["upcoming_requests"]["samples"]), 5)
        self.assertEqual(report["upcoming_requests"]["requests_per_run"]["sample_count"], 5)
        self.assertFalse(report["history"]["recorded"])
