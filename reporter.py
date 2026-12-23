#!/usr/bin/env python3
"""Run the Fieldwork CLI, compare it with prior runs and forecast request load.

The reporter executes the existing CLI (project30.sh), captures its JSON report,
stores a compact history entry, checks for regressions against the previous run
of the same mode, and fits a small linear trend over recent runs to estimate
upcoming HTTP request volume, mean request latency and run duration.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from html_report import render_html

ROOT = Path(__file__).resolve().parent
DEFAULT_REPORTS_DIR = ROOT / "reports"
DEFAULT_WINDOW = 10
DEFAULT_TIMEOUT_SECONDS = 900.0
SCHEMA_VERSION = 1
MAX_TAIL_LINES = 40
MAX_TAIL_CHARS = 6000

STATUS_SEVERITY = {"passed": 0, "skipped": 1, "failed": 2}


class ReporterError(RuntimeError):
    """A user-facing error while loading or interpreting a report."""


# ---------------------------------------------------------------------------
# Paths, time and JSON helpers
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def absolute_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def display_path(path: str | Path) -> str:
    resolved = absolute_path(path)
    try:
        return str(resolved.relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(resolved)


def round_number(value: float | int | None, digits: int = 3) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def as_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def tail(text: str | None, max_lines: int = MAX_TAIL_LINES, max_chars: int = MAX_TAIL_CHARS) -> str | None:
    if not text:
        return None
    lines = text.splitlines()
    result = "\n".join(lines[-max_lines:])
    if len(result) > max_chars:
        result = result[-max_chars:]
    return result or None


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Report normalization
# ---------------------------------------------------------------------------


def normalize_operations(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = report.get("operations")
    if not isinstance(raw, dict):
        raise ReporterError("Report has no 'operations' object")
    operations: dict[str, dict[str, Any]] = {}
    for key, row in raw.items():
        name = str(key)
        if isinstance(row, dict):
            status = row.get("status")
            status = str(status) if isinstance(status, str) and status else "unknown"
            service = row.get("service")
            item: dict[str, Any] = {
                "service": str(service) if isinstance(service, str) else None,
                "status": status,
            }
            error = row.get("error")
            if error not in (None, ""):
                item["error"] = str(error)
        elif isinstance(row, str):
            item = {"service": None, "status": row or "unknown"}
        else:
            item = {"service": None, "status": "unknown"}
        operations[name] = item
    return operations


def extract_request_metrics(report: dict[str, Any]) -> dict[str, Any] | None:
    raw = report.get("requests")
    if not isinstance(raw, dict):
        return None
    total = as_number(raw.get("total"))
    if total is None or total < 0 or total != int(total):
        return None
    total = int(total)
    failed_value = as_number(raw.get("failed"))
    failed = int(failed_value) if failed_value is not None and failed_value >= 0 else 0
    total_ms = as_number(raw.get("total_ms"))
    mean_ms = as_number(raw.get("mean_ms"))
    if mean_ms is None and total_ms is not None and total > 0:
        mean_ms = total_ms / total
    return {
        "total": total,
        "failed": failed,
        "total_ms": round_number(total_ms),
        "mean_ms": round_number(mean_ms),
    }


def record_from_report(
    report: Any,
    *,
    timestamp: str | None = None,
    duration_ms: float | None = None,
    test_exit_code: int | None = None,
    fallback_mode: str | None = None,
) -> dict[str, Any]:
    """Turn a raw CLI report or an existing history entry into a run record."""
    if not isinstance(report, dict):
        raise ReporterError("Report root must be a JSON object")
    operations = normalize_operations(report)

    passed = sum(1 for row in operations.values() if row["status"] == "passed")
    skipped = sum(1 for row in operations.values() if row["status"] == "skipped")
    total = len(operations)
    failed = total - passed - skipped
    pass_rate = round_number(passed / total * 100.0) if total else 0.0

    mode = report.get("mode")
    if not isinstance(mode, str) or not mode.strip():
        mode = fallback_mode or "read-only"

    run_timestamp = timestamp
    if run_timestamp is None:
        candidate = report.get("timestamp", report.get("generated_at"))
        run_timestamp = candidate if isinstance(candidate, str) and candidate else None

    elapsed = duration_ms if duration_ms is not None else report.get("duration_ms")
    elapsed_value = as_number(elapsed)
    elapsed_ms = round_number(elapsed_value) if elapsed_value is not None else None

    exit_code = test_exit_code if test_exit_code is not None else report.get("test_exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        exit_code = None

    error = report.get("error")
    error_text = str(error) if error not in (None, "") else None

    def optional_text(key: str) -> str | None:
        value = report.get(key)
        return str(value) if isinstance(value, str) and value else None

    return {
        "timestamp": run_timestamp,
        "mode": mode,
        "test_exit_code": exit_code,
        "duration_ms": elapsed_ms,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "total": total,
        "pass_rate": pass_rate,
        "error": error_text,
        "requests": extract_request_metrics(report),
        "site": optional_text("site"),
        "api": optional_text("api"),
        "auth": optional_text("auth"),
        "operations": operations,
    }


def load_json_file(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        raise ReporterError(f"File not found: {display_path(path)}") from exc
    except json.JSONDecodeError as exc:
        raise ReporterError(f"Invalid JSON in {display_path(path)}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ReporterError(f"File is not valid UTF-8: {display_path(path)}") from exc
    except OSError as exc:
        raise ReporterError(f"Could not read {display_path(path)}: {exc}") from exc


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def load_history(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    if not path.exists():
        return records, warnings
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        warnings.append(f"Ignoring history {display_path(path)}: file is not valid UTF-8")
        return records, warnings
    except OSError as exc:
        warnings.append(f"Could not read history {display_path(path)}: {exc}")
        return records, warnings
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            if not isinstance(raw, dict):
                raise ReporterError("entry is not a JSON object")
            if not isinstance(raw.get("mode"), str) or not raw.get("mode"):
                raise ReporterError("entry has no mode")
            record = record_from_report(raw)
            if not isinstance(record.get("timestamp"), str) or not record["timestamp"]:
                raise ReporterError("entry has no timestamp")
        except (json.JSONDecodeError, ReporterError) as exc:
            warnings.append(f"Ignoring history line {line_number} in {display_path(path)}: {exc}")
            continue
        records.append(record)
    return records, warnings


def append_history(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_newline = False
    if path.exists() and path.stat().st_size > 0:
        with path.open("rb") as handle:
            handle.seek(-1, os.SEEK_END)
            needs_newline = handle.read(1) != b"\n"
    line = json.dumps(record, sort_keys=True, separators=(",", ":"))
    with path.open("a", encoding="utf-8") as handle:
        if needs_newline:
            handle.write("\n")
        handle.write(line + "\n")


# ---------------------------------------------------------------------------
# Regression comparison
# ---------------------------------------------------------------------------


def _severity(status: str) -> int:
    return STATUS_SEVERITY.get(status, 2)


def _delta(current: dict[str, Any], baseline: dict[str, Any], key: str) -> float | int | None:
    a = as_number(current.get(key))
    b = as_number(baseline.get(key))
    if a is None or b is None:
        return None
    value = a - b
    return int(value) if value == int(value) and isinstance(current.get(key), int) and isinstance(baseline.get(key), int) else round_number(value)


def _nested_request_value(record: dict[str, Any], key: str) -> float | None:
    requests = record.get("requests")
    if not isinstance(requests, dict):
        return None
    return as_number(requests.get(key))


def empty_regression(status: str, reasons: list[str] | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reasons": reasons or [],
        "regressions": [],
        "fixed": [],
        "improvements": [],
        "status_changes": [],
        "new_operations": [],
        "removed_operations": [],
        "run_error": None,
        "deltas": {},
    }


def compare_runs(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    current_ops: dict[str, dict[str, Any]] = current["operations"]
    baseline_ops: dict[str, dict[str, Any]] = baseline["operations"]

    regressions: list[dict[str, Any]] = []
    fixed: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    status_changes: list[dict[str, Any]] = []
    new_operations: list[dict[str, Any]] = []
    removed_operations: list[dict[str, Any]] = []

    for key in sorted(current_ops.keys() - baseline_ops.keys()):
        row = current_ops[key]
        new_operations.append(
            {
                "operation": key,
                "service": row.get("service"),
                "status": row["status"],
                "error": row.get("error"),
            }
        )

    for key in sorted(baseline_ops.keys() - current_ops.keys()):
        row = baseline_ops[key]
        removed = {
            "operation": key,
            "service": row.get("service"),
            "baseline_status": row["status"],
            "error": row.get("error"),
        }
        removed_operations.append(removed)
        regressions.append(
            {
                "operation": key,
                "service": row.get("service"),
                "from": row["status"],
                "to": None,
                "error": None,
                "reason": "operation removed since baseline",
            }
        )

    for key in sorted(current_ops.keys() & baseline_ops.keys()):
        before = baseline_ops[key]
        after = current_ops[key]
        if before["status"] == after["status"]:
            continue
        change = {
            "operation": key,
            "service": after.get("service") or before.get("service"),
            "from": before["status"],
            "to": after["status"],
            "error": after.get("error"),
        }
        status_changes.append(change)
        before_severity = _severity(before["status"])
        after_severity = _severity(after["status"])
        if after_severity > before_severity:
            item = dict(change)
            if before["status"] == "passed" and after["status"] == "skipped":
                item["reason"] = "coverage lost (passed -> skipped)"
            elif before["status"] == "skipped" and after["status"] == "failed":
                item["reason"] = "skipped check now fails"
            else:
                item["reason"] = f"status changed {before['status']} -> {after['status']}"
            regressions.append(item)
        elif after_severity < before_severity:
            improvements.append(change)
            if after["status"] == "passed":
                fixed.append(change)

    run_error = {"baseline": baseline.get("error"), "current": current.get("error")}
    if baseline.get("error") is None and current.get("error") is not None:
        regressions.append(
            {
                "operation": "<run>",
                "service": None,
                "from": None,
                "to": "error",
                "error": current.get("error"),
                "reason": "run-level error appeared",
            }
        )
    elif baseline.get("error") is not None and current.get("error") is None:
        improvements.append(
            {
                "operation": "<run>",
                "service": None,
                "from": "error",
                "to": "ok",
                "error": None,
            }
        )
        fixed.append(
            {
                "operation": "<run>",
                "service": None,
                "from": "error",
                "to": "ok",
                "error": None,
            }
        )

    reasons: list[str] = []
    run_error_regressions = sum(1 for item in regressions if item.get("operation") == "<run>")
    status_regressions = sum(
        1
        for item in regressions
        if item.get("to") is not None and item.get("operation") != "<run>"
    )
    removed_count = len(removed_operations)
    if status_regressions:
        reasons.append(f"{status_regressions} check(s) regressed since the baseline")
    if removed_count:
        reasons.append(f"{removed_count} check(s) disappeared since the baseline")
    if run_error_regressions:
        reasons.append("the run-level error state regressed")

    deltas = {
        "passed": _delta(current, baseline, "passed"),
        "failed": _delta(current, baseline, "failed"),
        "skipped": _delta(current, baseline, "skipped"),
        "total": _delta(current, baseline, "total"),
        "pass_rate_points": _delta(current, baseline, "pass_rate"),
        "requests_total": (
            None
            if _nested_request_value(current, "total") is None
            or _nested_request_value(baseline, "total") is None
            else _delta_nested(current, baseline, "total")
        ),
        "mean_request_ms": (
            None
            if _nested_request_value(current, "mean_ms") is None
            or _nested_request_value(baseline, "mean_ms") is None
            else _delta_nested(current, baseline, "mean_ms")
        ),
    }

    regressions.sort(key=lambda item: (str(item.get("operation") or ""), str(item.get("from") or ""), str(item.get("to") or "")))
    improvements.sort(key=lambda item: (str(item.get("operation") or ""), str(item.get("from") or ""), str(item.get("to") or "")))
    fixed.sort(key=lambda item: str(item.get("operation") or ""))

    return {
        "status": "regression" if regressions else "no_regression",
        "reasons": reasons,
        "regressions": regressions,
        "fixed": fixed,
        "improvements": improvements,
        "status_changes": status_changes,
        "new_operations": new_operations,
        "removed_operations": removed_operations,
        "run_error": run_error,
        "deltas": deltas,
    }


def _delta_nested(current: dict[str, Any], baseline: dict[str, Any], key: str) -> float | int | None:
    a = _nested_request_value(current, key)
    b = _nested_request_value(baseline, key)
    if a is None or b is None:
        return None
    value = a - b
    if key == "total" and value == int(value):
        return int(value)
    return round_number(value)


# ---------------------------------------------------------------------------
# Request forecast (linear regression + historical mean)
# ---------------------------------------------------------------------------


def linear_regression(values: Sequence[float]) -> dict[str, float | int] | None:
    """Ordinary least-squares fit over evenly spaced runs, predicting the next run."""
    count = len(values)
    if count < 2:
        return None
    xs = list(range(count))
    x_mean = sum(xs) / count
    y_mean = sum(values) / count
    sxx = sum((x - x_mean) ** 2 for x in xs)
    if sxx == 0:
        return None
    sxy = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, values))
    slope = sxy / sxx
    intercept = y_mean - slope * x_mean
    next_x = count
    predicted = intercept + slope * next_x
    ss_tot = sum((y - y_mean) ** 2 for y in values)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, values))
    if ss_tot <= 1e-12:
        r_squared = 1.0 if ss_res <= 1e-12 else 0.0
    else:
        r_squared = 1.0 - ss_res / ss_tot
    r_squared = max(0.0, min(1.0, r_squared))
    return {
        "slope": slope,
        "intercept": intercept,
        "r_squared": r_squared,
        "predicted_next": predicted,
        "next_x": next_x,
    }


def forecast_values(values: Sequence[float]) -> dict[str, Any]:
    cleaned = [float(value) for value in values if as_number(value) is not None]
    count = len(cleaned)
    if count == 0:
        return {
            "sample_count": 0,
            "mean": None,
            "predicted_next": None,
            "regression": None,
        }
    mean = sum(cleaned) / count
    fit = linear_regression(cleaned)
    if fit is None:
        return {
            "sample_count": count,
            "mean": round_number(mean),
            "predicted_next": round_number(mean),
            "regression": None,
        }
    predicted = max(0.0, float(fit["predicted_next"]))
    return {
        "sample_count": count,
        "mean": round_number(mean),
        "predicted_next": round_number(predicted),
        "regression": {
            "slope": round_number(fit["slope"], 6),
            "intercept": round_number(fit["intercept"], 6),
            "r_squared": round_number(fit["r_squared"], 6),
            "next_x": fit["next_x"],
            "clamped_to_zero": float(fit["predicted_next"]) < 0.0,
        },
    }


def _series(records: Iterable[dict[str, Any]], getter: Callable[[dict[str, Any]], float | None], window: int) -> list[float]:
    values: list[float] = []
    for record in records:
        value = as_number(getter(record))
        if value is not None:
            values.append(value)
    return values[-window:]


def build_upcoming_forecast(records: Sequence[dict[str, Any]], mode: str, window: int) -> dict[str, Any]:
    same_mode = [record for record in records if record.get("mode") == mode]
    request_values = _series(
        same_mode,
        lambda record: (record.get("requests") or {}).get("total") if isinstance(record.get("requests"), dict) else None,
        window,
    )
    latency_values = _series(
        same_mode,
        lambda record: (record.get("requests") or {}).get("mean_ms") if isinstance(record.get("requests"), dict) else None,
        window,
    )
    duration_values = _series(same_mode, lambda record: record.get("duration_ms"), window)

    requests_forecast = forecast_values(request_values)
    latency_forecast = forecast_values(latency_values)
    duration_forecast = forecast_values(duration_values)

    samples = []
    for record in same_mode[-window:]:
        req = record.get("requests") if isinstance(record.get("requests"), dict) else {}
        samples.append(
            {
                "timestamp": record.get("timestamp"),
                "requests_total": req.get("total"),
                "passed": record.get("passed"),
                "failed": record.get("failed"),
                "skipped": record.get("skipped"),
                "total": record.get("total"),
                "pass_rate": record.get("pass_rate"),
                "mean_request_ms": req.get("mean_ms"),
                "duration_ms": record.get("duration_ms"),
            }
        )

    notes: list[str] = []
    if requests_forecast["sample_count"] == 0:
        notes.append("No HTTP request telemetry was found for this mode; request volume cannot be forecast yet.")
    elif requests_forecast["sample_count"] < 2:
        notes.append("Only one sample with request telemetry is available; the forecast equals that run. Run the suite again for a linear trend.")
    elif requests_forecast["sample_count"] < 3:
        notes.append("The request forecast is based on only two samples; treat it as provisional.")
    if latency_forecast["sample_count"] == 0 and requests_forecast["sample_count"] > 0:
        notes.append("Mean request latency telemetry is unavailable for the recorded runs.")

    return {
        "mode": mode,
        "window": window,
        "samples": samples,
        "requests_per_run": requests_forecast,
        "mean_request_ms": latency_forecast,
        "duration_ms": duration_forecast,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# Running the CLI and resolving baseline
# ---------------------------------------------------------------------------


def run_cli(raw_path: Path, write: bool, timeout: float) -> dict[str, Any]:
    command = ["bash", str(ROOT / "project30.sh")]
    if write:
        command.append("--write")
    command += ["--report", str(raw_path)]
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return {
            "command": command,
            "exit_code": proc.returncode,
            "duration_ms": (time.perf_counter() - started) * 1000.0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "timed_out": False,
            "error": None,
        }
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return {
            "command": command,
            "exit_code": None,
            "duration_ms": (time.perf_counter() - started) * 1000.0,
            "stdout": stdout,
            "stderr": stderr,
            "timed_out": True,
            "error": f"CLI timed out after {timeout:g} seconds",
        }
    except OSError as exc:
        return {
            "command": command,
            "exit_code": None,
            "duration_ms": (time.perf_counter() - started) * 1000.0,
            "stdout": "",
            "stderr": "",
            "timed_out": False,
            "error": f"Could not start test CLI: {exc}",
        }


def display_command(write: bool, raw_path: Path) -> list[str]:
    command = ["bash", display_path(ROOT / "project30.sh")]
    if write:
        command.append("--write")
    command += ["--report", display_path(raw_path)]
    return command


def resolve_baseline(
    baseline_raw: Any | None,
    baseline_path: Path | None,
    history_records: Sequence[dict[str, Any]],
    history_path: Path,
    mode: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if baseline_path is not None:
        record = record_from_report(baseline_raw, fallback_mode=mode)
        return record, {"source": "file", "path": display_path(baseline_path)}
    same_mode = [record for record in history_records if record.get("mode") == mode]
    if not same_mode:
        return None, None
    return same_mode[-1], {"source": "history", "path": display_path(history_path)}


def baseline_missing(current_mode: str) -> dict[str, Any]:
    result = empty_regression(
        "baseline_missing",
        [f"No earlier '{current_mode}' run was found in history; this run becomes the comparison baseline."],
    )
    result["deltas"] = {
        "passed": None,
        "failed": None,
        "skipped": None,
        "total": None,
        "pass_rate_points": None,
        "requests_total": None,
        "mean_request_ms": None,
    }
    return result


# ---------------------------------------------------------------------------
# Report assembly and Markdown rendering
# ---------------------------------------------------------------------------


def summarize_current(record: dict[str, Any]) -> dict[str, Any]:
    failures = []
    for key in sorted(record["operations"]):
        row = record["operations"][key]
        if row["status"] != "passed":
            failures.append(
                {
                    "operation": key,
                    "service": row.get("service"),
                    "status": row["status"],
                    "error": row.get("error"),
                }
            )
    return {
        "timestamp": record.get("timestamp"),
        "mode": record.get("mode"),
        "site": record.get("site"),
        "api": record.get("api"),
        "auth": record.get("auth"),
        "passed": record["passed"],
        "failed": record["failed"],
        "skipped": record["skipped"],
        "total": record["total"],
        "pass_rate": record["pass_rate"],
        "error": record.get("error"),
        "requests": record.get("requests"),
        "duration_ms": record.get("duration_ms"),
        "failures": failures,
        "operations": record["operations"],
    }


def summarize_baseline(record: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": info.get("source"),
        "path": info.get("path"),
        "timestamp": record.get("timestamp"),
        "mode": record.get("mode"),
        "site": record.get("site"),
        "api": record.get("api"),
        "auth": record.get("auth"),
        "passed": record["passed"],
        "failed": record["failed"],
        "skipped": record["skipped"],
        "total": record["total"],
        "pass_rate": record["pass_rate"],
        "error": record.get("error"),
        "requests": record.get("requests"),
        "duration_ms": record.get("duration_ms"),
        "test_exit_code": record.get("test_exit_code"),
    }


def overall_status(
    current: dict[str, Any] | None,
    regression: dict[str, Any],
    test_info: dict[str, Any],
) -> str:
    if current is None or test_info.get("error"):
        return "error"
    if current.get("error"):
        return "error"
    if current["failed"] or current["skipped"]:
        return "failed"
    if regression["status"] == "regression":
        return "failed"
    exit_code = test_info.get("exit_code")
    if exit_code is not None and exit_code != 0:
        return "failed"
    return "passed"


def default_output_path(mode: str) -> Path:
    if mode == "write":
        return DEFAULT_REPORTS_DIR / "regression-write.json"
    if mode == "read-only":
        return DEFAULT_REPORTS_DIR / "regression.json"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", mode).strip("-") or "run"
    return DEFAULT_REPORTS_DIR / f"regression-{safe}.json"


def default_markdown_path(output: Path) -> Path:
    if output.suffix.lower() == ".json":
        return output.with_suffix(".md")
    return output.with_name(output.name + ".md")


def md_cell(value: Any, limit: int = 300) -> str:
    if value is None:
        return "—"
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def fmt_number(value: Any, digits: int = 2) -> str:
    number = as_number(value)
    if number is None:
        return "n/a"
    return f"{number:,.{digits}f}"


def fmt_signed(value: Any, digits: int = 0, suffix: str = "") -> str:
    if value is None:
        return "n/a"
    if isinstance(value, int) and digits == 0:
        return f"{value:+d}{suffix}"
    number = as_number(value)
    if number is None:
        return "n/a"
    return f"{number:+,.{digits}f}{suffix}"


def status_badge(status: str) -> str:
    return {
        "passed": "PASSED",
        "failed": "FAILED",
        "error": "ERROR",
        "regression": "REGRESSION DETECTED",
        "no_regression": "NO REGRESSION",
        "baseline_missing": "NO BASELINE YET",
        "unavailable": "UNAVAILABLE",
    }.get(status, status.upper().replace("_", " "))


def render_markdown(report: dict[str, Any], json_report_path: str) -> str:
    lines: list[str] = []
    lines.append("# Fieldwork regression report")
    lines.append("")
    lines.append(f"- **Status:** {status_badge(report['status'])}")
    lines.append(f"- **Generated:** {report.get('generated_at') or 'unknown'}")
    lines.append(f"- **Mode:** `{report.get('mode') or 'unknown'}`")
    lines.append("")

    test = report.get("test") or {}
    current = report.get("current")
    lines.append("## Test run")
    lines.append("")
    if test.get("command"):
        lines.append(f"- Command: `{' '.join(str(part) for part in test['command'])}`")
    elif test.get("raw_report"):
        lines.append(f"- Loaded existing report: `{test['raw_report']}`")
    if test.get("exit_code") is not None:
        lines.append(f"- CLI exit code: `{test['exit_code']}`")
    if test.get("duration_ms") is not None:
        lines.append(f"- Wall-clock duration: {fmt_number(test['duration_ms'] / 1000.0, 2)} s")
    if test.get("error"):
        lines.append(f"- **Test error:** {md_cell(test['error'], 1000)}")
    if current:
        lines.append(
            f"- Result: **{current['passed']}/{current['total']} passed** "
            f"({fmt_number(current['pass_rate'], 1)}%), "
            f"{current['failed']} failed, {current['skipped']} skipped"
        )
        req = current.get("requests")
        if isinstance(req, dict):
            lines.append(
                f"- HTTP requests: {req.get('total', 0)} total, {req.get('failed', 0)} failed, "
                f"mean {fmt_number(req.get('mean_ms'), 2)} ms/request, "
                f"total {fmt_number(req.get('total_ms'), 2)} ms"
            )
        else:
            lines.append("- HTTP requests: telemetry unavailable in this report")
        if current.get("error"):
            lines.append(f"- **Run-level error:** {md_cell(current['error'], 1000)}")
    else:
        lines.append("- No valid test report was available for analysis.")
    lines.append("")

    lines.append("## Regression vs baseline")
    lines.append("")
    baseline = report.get("baseline")
    regression = report.get("regression") or empty_regression("unavailable")
    if baseline:
        source = baseline.get("source") or "history"
        lines.append(
            f"- Baseline: {baseline.get('passed')}/{baseline.get('total')} passed "
            f"(`{baseline.get('mode')}`, {baseline.get('timestamp') or 'unknown time'}, "
            f"from {source} `{baseline.get('path') or 'n/a'}`)"
        )
    else:
        lines.append("- Baseline: none")
    lines.append(f"- Comparison: **{status_badge(regression.get('status', 'unavailable'))}**")
    for reason in regression.get("reasons", []):
        lines.append(f"- {reason}")
    deltas = regression.get("deltas") or {}
    if baseline and any(value is not None for value in deltas.values()):
        parts = [
            f"passed {fmt_signed(deltas.get('passed'))}",
            f"failed {fmt_signed(deltas.get('failed'))}",
            f"skipped {fmt_signed(deltas.get('skipped'))}",
            f"total {fmt_signed(deltas.get('total'))}",
            f"pass rate {fmt_signed(deltas.get('pass_rate_points'), 2, ' pts')}",
        ]
        if deltas.get("requests_total") is not None:
            parts.append(f"requests {fmt_signed(deltas.get('requests_total'))}")
        if deltas.get("mean_request_ms") is not None:
            parts.append(f"mean request latency {fmt_signed(deltas.get('mean_request_ms'), 2, ' ms')}")
        lines.append("- Deltas: " + ", ".join(parts))
    lines.append("")

    if regression.get("regressions"):
        lines.append("### Regressions")
        lines.append("")
        lines.append("| Operation | Baseline | Current | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for item in regression["regressions"]:
            lines.append(
                f"| {md_cell(item.get('operation'))} | {md_cell(item.get('from') or '—')} | "
                f"{md_cell(item.get('to') or 'removed')} | "
                f"{md_cell(item.get('reason') or item.get('error') or '')} |"
            )
        lines.append("")

    if regression.get("improvements"):
        lines.append("### Fixed or improved")
        lines.append("")
        lines.append("| Operation | Baseline | Current | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for item in regression["improvements"]:
            lines.append(
                f"| {md_cell(item.get('operation'))} | {md_cell(item.get('from'))} | "
                f"{md_cell(item.get('to'))} | {md_cell(item.get('error') or 'improved')} |"
            )
        lines.append("")

    if regression.get("new_operations"):
        lines.append("### New operations")
        lines.append("")
        lines.append("| Operation | Service | Status | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for item in regression["new_operations"]:
            lines.append(
                f"| {md_cell(item.get('operation'))} | {md_cell(item.get('service'))} | "
                f"{md_cell(item.get('status'))} | {md_cell(item.get('error') or '')} |"
            )
        lines.append("")

    reported_status_changes = {
        (item.get("operation"), item.get("from"), item.get("to"))
        for item in regression.get("regressions", []) + regression.get("improvements", [])
    }
    other_changes = [
        item
        for item in regression.get("status_changes", [])
        if (item.get("operation"), item.get("from"), item.get("to")) not in reported_status_changes
    ]
    if other_changes:
        lines.append("### Other status changes")
        lines.append("")
        lines.append("| Operation | Baseline | Current | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for item in other_changes:
            lines.append(
                f"| {md_cell(item.get('operation'))} | {md_cell(item.get('from'))} | "
                f"{md_cell(item.get('to'))} | {md_cell(item.get('error') or '')} |"
            )
        lines.append("")

    if current and current.get("failures"):
        lines.append("## Current non-passing checks")
        lines.append("")
        lines.append("| Operation | Status | Error |")
        lines.append("| --- | --- | --- |")
        for item in current["failures"]:
            lines.append(
                f"| {md_cell(item.get('operation'))} | {md_cell(item.get('status'))} | "
                f"{md_cell(item.get('error'), 400)} |"
            )
        lines.append("")

    upcoming = report.get("upcoming_requests") or {}
    req_forecast = upcoming.get("requests_per_run") or {}
    lat_forecast = upcoming.get("mean_request_ms") or {}
    dur_forecast = upcoming.get("duration_ms") or {}
    lines.append("## Upcoming request forecast")
    lines.append("")
    lines.append(
        f"Window: last {upcoming.get('window', 0)} `{upcoming.get('mode')}` run(s) "
        "with available telemetry."
    )
    lines.append("")
    lines.append("| Metric | Historical mean | Predicted next run | Samples | Slope per run | R² |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for label, metric, digits in (
        ("HTTP requests per run", req_forecast, 2),
        ("Mean request latency (ms)", lat_forecast, 2),
        ("Run duration (ms)", dur_forecast, 2),
    ):
        fit = metric.get("regression") if isinstance(metric, dict) else None
        fit = fit if isinstance(fit, dict) else {}
        lines.append(
            f"| {label} | {fmt_number(metric.get('mean'), digits)} | "
            f"{fmt_number(metric.get('predicted_next'), digits)} | "
            f"{metric.get('sample_count', 0)} | {fmt_number(fit.get('slope'), 2)} | "
            f"{fmt_number(fit.get('r_squared'), 3)} |"
        )
    lines.append("")
    if req_forecast.get("sample_count", 0) > 0:
        method = (
            "linear regression"
            if req_forecast.get("regression")
            else "historical mean; linear regression needs at least two samples"
        )
        lines.append(
            f"- Expected HTTP requests in the next run: **{fmt_number(req_forecast.get('predicted_next'), 2)}** "
            f"({method}); historical mean **{fmt_number(req_forecast.get('mean'), 2)}**."
        )
    else:
        lines.append("- Expected HTTP requests in the next run: n/a (no request telemetry recorded yet).")
    if lat_forecast.get("sample_count", 0) > 0:
        method = "linear regression" if lat_forecast.get("regression") else "historical mean"
        lines.append(
            f"- Expected mean request latency: **{fmt_number(lat_forecast.get('predicted_next'), 2)} ms** "
            f"({method}); historical mean **{fmt_number(lat_forecast.get('mean'), 2)} ms**."
        )
    for note in upcoming.get("notes", []):
        lines.append(f"- Note: {note}")
    lines.append("")

    if report.get("warnings"):
        lines.append("## Warnings")
        lines.append("")
        for warning in report["warnings"]:
            lines.append(f"- {md_cell(warning, 1000)}")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"JSON regression report: `{json_report_path}`")
    raw_path = test.get("raw_report")
    if raw_path:
        lines.append("")
        lines.append(f"Raw CLI report: `{raw_path}`")
    lines.append("")
    return "\n".join(lines)


def print_summary(report: dict[str, Any], json_path: Path, markdown_path: Path | None) -> None:
    current = report.get("current")
    if current:
        print(
            f"Test: {current['passed']}/{current['total']} passed "
            f"({fmt_number(current['pass_rate'], 1)}%), {current['failed']} failed, "
            f"{current['skipped']} skipped [{report.get('mode')}]"
        )
        req = current.get("requests")
        if isinstance(req, dict):
            print(
                f"HTTP requests: {req.get('total', 0)} total, {req.get('failed', 0)} failed, "
                f"mean {fmt_number(req.get('mean_ms'), 2)} ms/request"
            )
    else:
        test = report.get("test") or {}
        print(f"Test: report unavailable ({test.get('error') or 'unknown error'})")

    regression = report.get("regression") or {}
    print(f"Regression: {status_badge(regression.get('status', 'unavailable'))}")
    for reason in regression.get("reasons", []):
        print(f"  - {reason}")

    current_summary = report.get("current") or {}
    failures = current_summary.get("failures") or []
    for item in failures[:10]:
        detail = item.get("error") or ""
        print(f"  {item.get('status', 'failed')}: {item.get('operation')} {detail}".rstrip())
    if len(failures) > 10:
        print(f"  ... and {len(failures) - 10} more non-passing check(s)")

    upcoming = report.get("upcoming_requests") or {}
    req = upcoming.get("requests_per_run") or {}
    lat = upcoming.get("mean_request_ms") or {}
    if req.get("sample_count", 0) > 0:
        method = "regression" if req.get("regression") else "mean"
        print(
            f"Upcoming requests: mean {fmt_number(req.get('mean'), 2)}/run, "
            f"predicted next run {fmt_number(req.get('predicted_next'), 2)} ({method}, "
            f"{req.get('sample_count', 0)} sample(s))"
        )
    else:
        print("Upcoming requests: no request telemetry recorded yet")
    if lat.get("sample_count", 0) > 0:
        method = "regression" if lat.get("regression") else "mean"
        print(
            f"Mean request latency: mean {fmt_number(lat.get('mean'), 2)} ms, "
            f"predicted next run {fmt_number(lat.get('predicted_next'), 2)} ms ({method})"
        )

    print(f"Status: {status_badge(report.get('status', 'unknown'))}")
    print(f"Report: {display_path(json_path)}")
    if markdown_path is not None:
        print(f"Markdown: {display_path(markdown_path)}")
    for warning in report.get("warnings", []):
        print(f"Warning: {warning}", file=sys.stderr)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return parsed


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run the Fieldwork CLI (or analyze an existing raw report), compare the result "
            "with the previous run of the same mode, and forecast upcoming HTTP request "
            "volume and mean request latency."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 reporter.py\n"
            "  python3 reporter.py --write\n"
            "  python3 reporter.py --from-report reports/deployed.json --no-record\n"
        ),
    )
    parser.add_argument("--write", action="store_true", help="pass --write to the test CLI (uses write-mode report paths)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--from-report",
        type=Path,
        metavar="PATH",
        help="analyze an existing raw CLI JSON report instead of running the CLI",
    )
    source.add_argument(
        "--raw-report",
        type=Path,
        metavar="PATH",
        help="where the executed CLI writes its raw JSON report (default: reports/deployed[-write].json)",
    )
    parser.add_argument("--output", type=Path, metavar="PATH", help="regression report JSON path")
    parser.add_argument("--markdown", type=Path, metavar="PATH", help="Markdown report path (default: sibling .md of --output)")
    parser.add_argument("--no-markdown", action="store_true", help="do not write a Markdown report")
    parser.add_argument(
        "--history",
        type=Path,
        default=DEFAULT_REPORTS_DIR / "history.jsonl",
        metavar="PATH",
        help="JSONL run history (default: reports/history.jsonl)",
    )
    parser.add_argument("--baseline", type=Path, metavar="PATH", help="explicit baseline raw report or history entry")
    parser.add_argument(
        "--window",
        type=positive_int,
        default=DEFAULT_WINDOW,
        metavar="N",
        help=f"number of recent runs used for the forecast (default: {DEFAULT_WINDOW})",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=DEFAULT_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help=f"timeout for the CLI process (default: {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    parser.add_argument("--no-record", action="store_true", help="do not append this run to the history file")
    parser.add_argument("--mock", action="store_true", help="generate a mock report with sample data for diagram preview")
    return parser.parse_args(argv)


def generate_mock_report(mode: str = "read-only") -> dict[str, Any]:
    """Produce a synthetic report with enough data for the HTML dashboard to render diagrams.

    The report mimics what reporter.py would produce after a real CLI run, but with
    deterministic values so the dashboards, trend charts and regression sections render
    immediately without needing an actual Fieldwork deployment.
    """
    import random as _rand

    services = ["asset", "workflow", "identity", "collaboration", "execution", "frontend",
                "keycloak", "reporting", "cors", "auth"]
    operations: dict[str, dict[str, Any]] = {}
    statuses = ["passed", "failed", "skipped"]
    for i, service in enumerate(services):
        status = _rand.choice(statuses)
        error = None
        if status == "failed":
            error = f"Mock error for {service}"
        operations[f"Check: {service}"] = {"service": service, "status": status}
        if error:
            operations[f"Check: {service}"]["error"] = error

    total = len(operations)
    passed = sum(1 for v in operations.values() if v["status"] == "passed")
    failed = sum(1 for v in operations.values() if v["status"] == "failed")
    skipped = sum(1 for v in operations.values() if v["status"] == "skipped")
    pass_rate = round(passed / total * 100.0, 1) if total else 0.0

    # Request telemetry – deterministic per mode
    if mode == "write":
        req_total = _rand.randint(30, 70)
        req_failed = _rand.randint(0, 5)
        req_mean_ms = _rand.randint(120, 200)
    else:
        req_total = _rand.randint(150, 200)
        req_failed = _rand.randint(0, 10)
        req_mean_ms = _rand.randint(100, 180)

    report = {
        "schema_version": 1,
        "generated_at": utc_now(),
        "status": "passed" if failed == 0 and skipped == 0 else "failed",
        "mode": mode,
        "test": {
            "source": "mock",
            "command": None,
            "exit_code": 0,
            "duration_ms": _rand.randint(20000, 45000),
            "raw_report": None,
            "error": None,
            "stdout_tail": None,
            "stderr_tail": None,
        },
        "current": {
            "timestamp": utc_now(),
            "mode": mode,
            "site": "https://example.test",
            "api": "https://api.example.test",
            "auth": "https://auth.example.test",
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "total": total,
            "pass_rate": pass_rate,
            "error": None,
            "requests": {
                "total": req_total,
                "failed": req_failed,
                "total_ms": round(req_total * req_mean_ms, 1),
                "mean_ms": req_mean_ms,
            },
            "operations": operations,
            "duration_ms": _rand.randint(20000, 45000),
        },
        "baseline": None,
        "regression": {
            "status": "baseline_missing",
            "reasons": ["No earlier run; this report becomes the baseline."],
            "regressions": [],
            "fixed": [],
            "improvements": [],
            "status_changes": [],
            "new_operations": [],
            "removed_operations": [],
            "deltas": {
                "passed": None,
                "failed": None,
                "skipped": None,
                "total": None,
                "pass_rate_points": None,
                "requests_total": None,
                "mean_request_ms": None,
            },
        },
        "upcoming_requests": {
            "mode": mode,
            "window": 10,
            "samples": [],
            "requests_per_run": {
                "sample_count": 1,
                "mean": req_total,
                "predicted_next": req_total,
                "regression": None,
            },
            "mean_request_ms": {
                "sample_count": 1,
                "mean": req_mean_ms,
                "predicted_next": req_mean_ms,
                "regression": None,
            },
            "duration_ms": {
                "sample_count": 1,
                "mean": _rand.randint(20000, 45000),
                "predicted_next": _rand.randint(20000, 45000),
                "regression": None,
            },
            "notes": [
                "Only one sample with request telemetry is available; the forecast equals that run. Run the suite again for a linear trend.",
            ],
        },
        "history": {
            "path": "reports/history.jsonl",
            "recorded": False,
            "runs_in_history": 0,
            "mode_runs_in_history": 0,
        },
        "warnings": [],
    }
    return report


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    generated_at = utc_now()
    warnings: list[str] = []

    if args.mock:
        from demo_report import build_demo
        mode = "write" if args.write else "read-only"
        report = build_demo(mode, args.window)
        output_override = absolute_path(args.output) if args.output is not None else None
        markdown_override = absolute_path(args.markdown) if args.markdown is not None else None
        output_path = output_override if output_override is not None else DEFAULT_REPORTS_DIR / "demo" / "report.json"
        markdown_path = default_markdown_path(output_path) if markdown_override is None else markdown_override
        write_json(output_path, report)
        if not args.no_markdown:
            markdown_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_path.write_text(render_markdown(report, display_path(output_path)), encoding="utf-8")
        # Generate Allure‑style HTML dashboard
        html_path = output_path.with_name(output_path.stem + ".html")
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_html(report, str(output_path)), encoding="utf-8")
        print_summary(report, output_path, None if args.no_markdown else markdown_path)
        print(f"HTML dashboard: {html_path}")
        return 0

    from_report = absolute_path(args.from_report) if args.from_report is not None else None
    output_override = absolute_path(args.output) if args.output is not None else None
    markdown_override = absolute_path(args.markdown) if args.markdown is not None else None
    history_path = absolute_path(args.history)
    baseline_path = absolute_path(args.baseline) if args.baseline is not None else None
    expected_mode = "write" if args.write else "read-only"

    if from_report is not None:
        raw_path = from_report
    elif args.raw_report is not None:
        raw_path = absolute_path(args.raw_report)
    else:
        raw_path = DEFAULT_REPORTS_DIR / ("deployed-write.json" if args.write else "deployed.json")

    history_records, history_warnings = load_history(history_path)
    warnings.extend(history_warnings)

    baseline_raw: Any | None = None
    if baseline_path is not None:
        try:
            baseline_raw = load_json_file(baseline_path)
            if not isinstance(baseline_raw, dict):
                raise ReporterError("Baseline root must be a JSON object")
            normalize_operations(baseline_raw)
        except ReporterError as exc:
            print(f"reporter: {exc}", file=sys.stderr)
            return 2

    current: dict[str, Any] | None = None
    current_mode = expected_mode
    test_info: dict[str, Any] = {
        "source": "existing-report" if from_report is not None else "executed",
        "command": None,
        "exit_code": None,
        "duration_ms": None,
        "timed_out": False,
        "raw_report": display_path(raw_path),
        "raw_report_found": False,
        "error": None,
        "stdout_tail": None,
        "stderr_tail": None,
    }

    if from_report is not None:
        try:
            raw_data = load_json_file(raw_path)
            test_info["raw_report_found"] = True
            current = record_from_report(raw_data, timestamp=generated_at, fallback_mode=expected_mode)
            current_mode = current["mode"]
        except ReporterError as exc:
            test_info["raw_report_found"] = raw_path.exists()
            test_info["error"] = str(exc)
    else:
        try:
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.unlink(missing_ok=True)
        except OSError as exc:
            test_info["error"] = f"Could not prepare raw report path {display_path(raw_path)}: {exc}"

        if test_info["error"] is None:
            run = run_cli(raw_path, args.write, args.timeout)
            elapsed = as_number(run.get("duration_ms"))
            test_info = {
                "source": "executed",
                "command": display_command(args.write, raw_path),
                "exit_code": run.get("exit_code"),
                "duration_ms": round_number(elapsed),
                "timed_out": bool(run.get("timed_out")),
                "raw_report": display_path(raw_path),
                "raw_report_found": raw_path.exists(),
                "error": run.get("error"),
                "stdout_tail": tail(run.get("stdout")),
                "stderr_tail": tail(run.get("stderr")),
            }
            report_data: Any = None
            report_error: str | None = None
            if raw_path.exists():
                try:
                    report_data = load_json_file(raw_path)
                except ReporterError as exc:
                    report_error = str(exc)
            else:
                report_error = f"CLI did not produce a raw report at {display_path(raw_path)}"

            if report_data is not None:
                try:
                    current = record_from_report(
                        report_data,
                        timestamp=generated_at,
                        duration_ms=elapsed,
                        test_exit_code=run.get("exit_code"),
                        fallback_mode=expected_mode,
                    )
                    current_mode = current["mode"]
                except ReporterError as exc:
                    report_error = str(exc)

            errors = [error for error in (run.get("error"), report_error) if error]
            test_info["error"] = "; ".join(errors) if errors else None

    if current is not None:
        current_mode = current["mode"]

    baseline: dict[str, Any] | None = None
    baseline_info: dict[str, Any] | None = None
    regression: dict[str, Any]
    if current is not None:
        try:
            baseline, baseline_info = resolve_baseline(
                baseline_raw,
                baseline_path,
                history_records,
                history_path,
                current_mode,
            )
        except ReporterError as exc:
            print(f"reporter: {exc}", file=sys.stderr)
            return 2
        if baseline is None:
            regression = baseline_missing(current_mode)
        else:
            if baseline.get("mode") != current_mode:
                warnings.append(
                    f"Explicit baseline mode '{baseline.get('mode')}' differs from current mode '{current_mode}'"
                )
            regression = compare_runs(current, baseline)
    else:
        regression = empty_regression(
            "unavailable",
            [test_info.get("error") or "Current test report is unavailable."],
        )

    recorded = False
    if current is not None and not args.no_record:
        try:
            append_history(history_path, current)
            recorded = True
        except OSError as exc:
            warnings.append(f"Could not append to history {display_path(history_path)}: {exc}")

    forecast_records = list(history_records)
    if current is not None:
        forecast_records.append(current)
    upcoming = build_upcoming_forecast(forecast_records, current_mode, args.window)

    mode_history_count = sum(1 for record in history_records if record.get("mode") == current_mode)
    if recorded:
        mode_history_count += 1

    total_history_count = len(history_records) + (1 if recorded else 0)
    status = overall_status(current, regression, test_info)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "status": status,
        "mode": current_mode,
        "test": test_info,
        "current": summarize_current(current) if current is not None else None,
        "baseline": summarize_baseline(baseline, baseline_info or {}) if baseline is not None else None,
        "regression": regression,
        "upcoming_requests": upcoming,
        "history": {
            "path": display_path(history_path),
            "recorded": recorded,
            "runs_in_history": total_history_count,
            "mode_runs_in_history": mode_history_count,
        },
        "warnings": warnings,
    }

    output_path = output_override if output_override is not None else default_output_path(current_mode)
    if markdown_override is not None:
        markdown_path: Path | None = markdown_override
    elif args.no_markdown:
        markdown_path = None
    else:
        markdown_path = default_markdown_path(output_path)

    try:
        write_json(output_path, report)
        if markdown_path is not None:
            markdown_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_path.write_text(render_markdown(report, display_path(output_path)), encoding="utf-8")
        html_path = output_path.with_suffix(".html")
        html_path.write_text(render_html(report, str(output_path)), encoding="utf-8")
    except OSError as exc:
        print(f"reporter: could not write report: {exc}", file=sys.stderr)
        return 2

    print_summary(report, output_path, markdown_path)
    print(f"HTML dashboard: {html_path}")
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
