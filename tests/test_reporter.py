import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import reporter  # noqa: E402


def raw_report(operations, *, mode="read-only", requests=None, error=None):
    report = {
        "site": "https://example.test",
        "api": "https://api.example.test",
        "auth": "https://auth.example.test",
        "mode": mode,
        "passed": sum(1 for row in operations.values() if row["status"] == "passed"),
        "total": len(operations),
        "operations": operations,
        "error": error,
    }
    if requests is not None:
        report["requests"] = requests
    return report


class LinearRegressionTests(unittest.TestCase):
    def test_perfect_line_predicts_next_value(self):
        fit = reporter.linear_regression([10.0, 12.0, 14.0])
        self.assertIsNotNone(fit)
        self.assertAlmostEqual(fit["slope"], 2.0)
        self.assertAlmostEqual(fit["intercept"], 10.0)
        self.assertAlmostEqual(fit["predicted_next"], 16.0)
        self.assertAlmostEqual(fit["r_squared"], 1.0)

    def test_constant_values_have_zero_slope(self):
        fit = reporter.linear_regression([5.0, 5.0, 5.0])
        self.assertIsNotNone(fit)
        self.assertAlmostEqual(fit["slope"], 0.0)
        self.assertAlmostEqual(fit["predicted_next"], 5.0)
        self.assertAlmostEqual(fit["r_squared"], 1.0)

    def test_single_value_uses_mean(self):
        result = reporter.forecast_values([42.0])
        self.assertEqual(result["sample_count"], 1)
        self.assertEqual(result["mean"], 42.0)
        self.assertEqual(result["predicted_next"], 42.0)
        self.assertIsNone(result["regression"])

    def test_empty_series(self):
        result = reporter.forecast_values([])
        self.assertEqual(result["sample_count"], 0)
        self.assertIsNone(result["mean"])
        self.assertIsNone(result["predicted_next"])
        self.assertIsNone(result["regression"])

    def test_negative_prediction_is_clamped(self):
        result = reporter.forecast_values([100.0, 10.0])
        self.assertEqual(result["predicted_next"], 0.0)
        self.assertTrue(result["regression"]["clamped_to_zero"])


class ComparisonTests(unittest.TestCase):
    def test_detects_regression_fix_removal_and_new_operation(self):
        baseline = reporter.record_from_report(
            raw_report(
                {
                    "Read: a": {"service": "asset", "status": "passed"},
                    "Read: b": {"service": "asset", "status": "passed"},
                    "Read: c": {"service": "asset", "status": "failed", "error": "boom"},
                    "Read: d": {"service": "asset", "status": "passed"},
                },
                requests={"total": 100, "failed": 0, "total_ms": 1000.0, "mean_ms": 10.0},
            ),
            timestamp="2026-01-01T00:00:00Z",
        )
        current = reporter.record_from_report(
            raw_report(
                {
                    "Read: a": {"service": "asset", "status": "failed", "error": "now broken"},
                    "Read: b": {"service": "asset", "status": "passed"},
                    "Read: c": {"service": "asset", "status": "passed"},
                    "Read: e": {"service": "asset", "status": "passed"},
                },
                requests={"total": 120, "failed": 1, "total_ms": 1800.0, "mean_ms": 15.0},
            ),
            timestamp="2026-01-02T00:00:00Z",
        )

        result = reporter.compare_runs(current, baseline)

        self.assertEqual(result["status"], "regression")
        self.assertEqual([item["operation"] for item in result["regressions"]], ["Read: a", "Read: d"])
        self.assertEqual([item["operation"] for item in result["fixed"]], ["Read: c"])
        self.assertEqual([item["operation"] for item in result["removed_operations"]], ["Read: d"])
        self.assertEqual([item["operation"] for item in result["new_operations"]], ["Read: e"])
        self.assertEqual(result["deltas"]["passed"], 0)
        self.assertEqual(result["deltas"]["failed"], 0)
        self.assertEqual(result["deltas"]["total"], 0)
        self.assertEqual(result["deltas"]["requests_total"], 20)
        self.assertEqual(result["deltas"]["mean_request_ms"], 5.0)

    def test_passed_to_skipped_is_coverage_regression(self):
        baseline = reporter.record_from_report(
            raw_report({"Read: a": {"status": "passed"}}), timestamp="2026-01-01T00:00:00Z"
        )
        current = reporter.record_from_report(
            raw_report({"Read: a": {"status": "skipped"}}), timestamp="2026-01-02T00:00:00Z"
        )
        result = reporter.compare_runs(current, baseline)
        self.assertEqual(result["status"], "regression")
        self.assertEqual(result["regressions"][0]["operation"], "Read: a")
        self.assertIn("coverage lost", result["regressions"][0]["reason"])

    def test_no_change_is_not_regression(self):
        report = raw_report({"Read: a": {"status": "passed"}})
        baseline = reporter.record_from_report(report, timestamp="2026-01-01T00:00:00Z")
        current = reporter.record_from_report(report, timestamp="2026-01-02T00:00:00Z")
        result = reporter.compare_runs(current, baseline)
        self.assertEqual(result["status"], "no_regression")
        self.assertEqual(result["regressions"], [])


class ForecastTests(unittest.TestCase):
    def test_forecast_uses_history_window_and_mean(self):
        records = []
        for index, total in enumerate([100, 110, 120]):
            record = reporter.record_from_report(
                raw_report(
                    {"Read: a": {"status": "passed"}},
                    requests={"total": total, "failed": 0, "total_ms": total * 2.0, "mean_ms": 2.0},
                ),
                timestamp=f"2026-01-0{index + 1}T00:00:00Z",
                duration_ms=1000.0 + index * 100.0,
                test_exit_code=0,
            )
            records.append(record)
        upcoming = reporter.build_upcoming_forecast(records, "read-only", window=2)
        requests = upcoming["requests_per_run"]
        self.assertEqual(requests["sample_count"], 2)
        self.assertEqual(requests["mean"], 115.0)
        self.assertEqual(requests["predicted_next"], 130.0)
        self.assertEqual(requests["regression"]["slope"], 10.0)
        self.assertEqual(len(upcoming["samples"]), 2)
        self.assertEqual(upcoming["duration_ms"]["predicted_next"], 1300.0)


class HistoryTests(unittest.TestCase):
    def test_corrupt_history_line_is_ignored_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            valid = reporter.record_from_report(
                raw_report({"Read: a": {"status": "passed"}}),
                timestamp="2026-01-01T00:00:00Z",
            )
            history.write_text("not-json\n" + json.dumps(valid) + "\n", encoding="utf-8")
            records, warnings = reporter.load_history(history)
            self.assertEqual(len(records), 1)
            self.assertEqual(len(warnings), 1)


class EndToEndTests(unittest.TestCase):
    def run_reporter(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "reporter.py"), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_first_run_then_regression(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history = tmp_path / "history.jsonl"
            raw1 = tmp_path / "raw1.json"
            raw2 = tmp_path / "raw2.json"
            out1 = tmp_path / "regression1.json"
            out2 = tmp_path / "regression2.json"
            markdown2 = tmp_path / "regression2.md"

            raw1.write_text(
                json.dumps(
                    raw_report(
                        {
                            "Read: one": {"service": "asset", "status": "passed"},
                            "Read: two": {"service": "asset", "status": "passed"},
                        },
                        requests={"total": 100, "failed": 0, "total_ms": 1000.0, "mean_ms": 10.0},
                    )
                ),
                encoding="utf-8",
            )
            first = self.run_reporter(
                "--from-report", str(raw1), "--history", str(history), "--output", str(out1)
            )
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            report1 = json.loads(out1.read_text(encoding="utf-8"))
            self.assertEqual(report1["status"], "passed")
            self.assertEqual(report1["regression"]["status"], "baseline_missing")
            self.assertTrue(report1["history"]["recorded"])
            self.assertEqual(report1["upcoming_requests"]["requests_per_run"]["predicted_next"], 100.0)
            self.assertTrue(out1.with_suffix(".md").exists())

            raw2.write_text(
                json.dumps(
                    raw_report(
                        {
                            "Read: one": {"service": "asset", "status": "failed", "error": "bad response"},
                            "Read: two": {"service": "asset", "status": "passed"},
                        },
                        requests={"total": 120, "failed": 1, "total_ms": 1800.0, "mean_ms": 15.0},
                    )
                ),
                encoding="utf-8",
            )
            second = self.run_reporter(
                "--from-report",
                str(raw2),
                "--history",
                str(history),
                "--output",
                str(out2),
                "--markdown",
                str(markdown2),
            )
            self.assertEqual(second.returncode, 1, second.stderr + second.stdout)
            report2 = json.loads(out2.read_text(encoding="utf-8"))
            self.assertEqual(report2["status"], "failed")
            self.assertEqual(report2["regression"]["status"], "regression")
            self.assertEqual(report2["regression"]["regressions"][0]["operation"], "Read: one")
            self.assertEqual(report2["upcoming_requests"]["requests_per_run"]["predicted_next"], 140.0)
            self.assertEqual(report2["history"]["mode_runs_in_history"], 2)
            self.assertEqual(len(history.read_text(encoding="utf-8").splitlines()), 2)
            markdown = markdown2.read_text(encoding="utf-8")
            self.assertIn("REGRESSION DETECTED", markdown)
            self.assertIn("Expected HTTP requests in the next run", markdown)

    def test_explicit_baseline_and_no_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            baseline = tmp_path / "baseline.json"
            current = tmp_path / "current.json"
            history = tmp_path / "history.jsonl"
            output = tmp_path / "regression.json"
            baseline.write_text(
                json.dumps(raw_report({"Read: a": {"status": "passed"}})), encoding="utf-8"
            )
            current.write_text(
                json.dumps(raw_report({"Read: a": {"status": "passed"}})), encoding="utf-8"
            )
            result = self.run_reporter(
                "--from-report",
                str(current),
                "--baseline",
                str(baseline),
                "--history",
                str(history),
                "--output",
                str(output),
                "--no-record",
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["baseline"]["source"], "file")
            self.assertEqual(report["regression"]["status"], "no_regression")
            self.assertFalse(report["history"]["recorded"])
            self.assertFalse(history.exists())

    def test_write_mode_forecast_is_separate_from_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history = tmp_path / "history.jsonl"
            report_path = tmp_path / "write.json"
            report_path.write_text(
                json.dumps(
                    raw_report(
                        {"Write: create": {"status": "passed"}, "Write: delete": {"status": "passed"}},
                        mode="write",
                        requests={"total": 50, "failed": 0, "total_ms": 500.0, "mean_ms": 10.0},
                    )
                ),
                encoding="utf-8",
            )
            result = self.run_reporter(
                "--from-report",
                str(report_path),
                "--history",
                str(history),
                "--output",
                str(tmp_path / "regression-write.json"),
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            report = json.loads((tmp_path / "regression-write.json").read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], "write")
            self.assertEqual(report["upcoming_requests"]["requests_per_run"]["predicted_next"], 50.0)


if __name__ == "__main__":
    unittest.main()
