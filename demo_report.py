"""Deterministic multi-run dashboard demonstration; never contacts a deployment."""
from datetime import datetime, timedelta, timezone


def build_demo(mode="read-only", window=12):
    from reporter import (
        record_from_report, summarize_current, summarize_baseline,
        compare_runs, build_upcoming_forecast,
    )

    services = ["asset", "workflow", "identity", "execution", "reporting", "frontend"]
    checks = ["List records", "Read details", "Validate payload", "Missing record",
              "Response schema", "Health", "Pagination", "Empty result"]
    latencies = [112, 119, 115, 130, 126, 142, 137, 154, 149, 163, 158, 181]
    counts = [160, 166, 163, 172, 168, 178, 174, 184, 180, 190, 187, 201]
    start = datetime(2026, 12, 13, 10, tzinfo=timezone.utc)
    runs = []
    for index, (latency, count) in enumerate(zip(latencies, counts)):
        operations = {}
        for service_index, service in enumerate(services):
            for check_index, check in enumerate(checks):
                ordinal = service_index * len(checks) + check_index
                status = "passed"
                if ordinal in {(index * 3) % 48, (index * 3 + 7) % 48}:
                    status = "failed"
                if ordinal == (index * 5 + 11) % 48:
                    status = "skipped"
                row = {"service": service, "status": status}
                if status == "failed":
                    row["error"] = "DEMO: expected HTTP 200, received HTTP 503"
                operations[f"{service}: {check}"] = row
        duration = count * latency + 2500 + index * 90
        runs.append(record_from_report({
            "mode": mode, "operations": operations,
            "requests": {"total": count, "failed": 2, "mean_ms": latency,
                         "total_ms": count * latency},
        }, timestamp=(start + timedelta(days=index)).isoformat(),
            duration_ms=duration, test_exit_code=1))

    current, baseline = runs[-1], runs[-2]
    forecast = build_upcoming_forecast(runs, mode, window)
    for sample, run in zip(forecast["samples"], runs[-window:]):
        sample.update({key: run[key] for key in
                       ("passed", "failed", "skipped", "total", "pass_rate")})
    summary = summarize_current(current)
    summary["operations"] = current["operations"]
    return {
        "schema_version": 1, "generated_at": current["timestamp"],
        "status": "failed", "mode": mode, "demo": True,
        "test": {"source": "mock", "exit_code": 1,
                 "duration_ms": current["duration_ms"], "error": None},
        "current": summary,
        "baseline": summarize_baseline(baseline, {"source": "synthetic", "path": "demo"}),
        "regression": compare_runs(current, baseline),
        "upcoming_requests": forecast,
        "history": {"recorded": False, "path": "Synthetic demo (not saved to live history)",
                    "runs_in_history": 12, "mode_runs_in_history": 12},
        "warnings": ["DEMO — all checks, timestamps and measurements are synthetic."],
    }
