"""Render a self-contained, Allure-style HTML dashboard for a regression report.

The dashboard deliberately has no external dependencies: all styles, scripts and
SVG charts are embedded so the report opens offline from the local filesystem.
"""

from __future__ import annotations

import html
import math
from collections import defaultdict
from typing import Any, Callable, Iterable, Sequence


# ---------------------------------------------------------------------------
# Formatting and small UI helpers
# ---------------------------------------------------------------------------


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def fmt_num(value: Any, digits: int = 0) -> str:
    result = number(value)
    if result is None:
        return "n/a"
    return f"{result:,.{digits}f}"


def fmt_signed(value: Any, digits: int = 0, suffix: str = "") -> str:
    if value is None:
        return "n/a"
    if isinstance(value, int) and digits == 0:
        return f"{value:+d}{suffix}"
    result = number(value)
    if result is None:
        return "n/a"
    return f"{result:+,.{digits}f}{suffix}"


def fmt_compact(value: Any) -> str:
    result = number(value)
    if result is None:
        return "n/a"
    magnitude = abs(result)
    if magnitude >= 1_000_000:
        return f"{result / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if magnitude >= 10_000:
        return f"{result / 1_000:.0f}k"
    if magnitude >= 1_000:
        return f"{result / 1_000:.1f}".rstrip("0").rstrip(".") + "k"
    if magnitude >= 100:
        return f"{result:.0f}"
    if magnitude >= 10:
        return f"{result:.1f}".rstrip("0").rstrip(".")
    return f"{result:.2f}".rstrip("0").rstrip(".")


def fmt_duration(ms: Any) -> str:
    result = number(ms)
    if result is None:
        return "n/a"
    if result >= 60_000:
        return f"{result / 60_000:.2f} min"
    if result >= 1_000:
        return f"{result / 1_000:.2f} s"
    return f"{result:.0f} ms"


def short_time(timestamp: Any) -> str:
    if not isinstance(timestamp, str) or not timestamp:
        return "run"
    cleaned = timestamp.replace("T", " ")
    if len(cleaned) >= 16:
        return cleaned[5:16]
    return timestamp


STATUS_LABELS = {"passed": "Passed", "failed": "Failed", "skipped": "Skipped"}
STATUS_COLORS = {"passed": "#16a34a", "failed": "#dc2626", "skipped": "#f59e0b"}

ICONS = {
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "x": '<path d="M18 6 6 18M6 6l12 12"/>',
    "skip": '<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/>',
    "alert": '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4M12 17h.01"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "timer": '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2M9 2h6M12 2v2"/>',
    "activity": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "trend": '<path d="m3 17 6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    "layers": '<path d="m12 2 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 17 9 5 9-5"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13"/><path d="M3 6h.01M3 12h.01M3 18h.01"/>',
    "history": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 2"/>',
    "database": '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    "compare": '<path d="M8 3 4 7l4 4"/><path d="M4 7h16"/><path d="m16 21 4-4-4-4"/><path d="M20 17H4"/>',
    "target": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    "file": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6"/>',
}


def icon(name: str, class_name: str = "") -> str:
    body = ICONS.get(name, ICONS["activity"])
    return (
        f'<svg class="icon {class_name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{body}</svg>'
    )


def status_icon(status: str) -> str:
    return {"passed": "check", "failed": "x", "skipped": "skip"}.get(status, "alert")


def status_pill(status: str, text: str | None = None) -> str:
    label = text or STATUS_LABELS.get(status, str(status).replace("_", " ").title())
    return f'<span class="pill pill-{esc(status)}">{icon(status_icon(status), "icon-sm")}{esc(label)}</span>'


# ---------------------------------------------------------------------------
# SVG diagrams
# ---------------------------------------------------------------------------


def donut_svg(passed: int, failed: int, skipped: int, total: int) -> str:
    radius = 44.0
    circumference = 2.0 * math.pi * radius
    chart_total = max(total, passed + failed + skipped, 1)
    segments = [
        ("passed", passed, STATUS_COLORS["passed"]),
        ("failed", failed, STATUS_COLORS["failed"]),
        ("skipped", skipped, STATUS_COLORS["skipped"]),
    ]
    circles: list[str] = []
    offset = 0.0
    for name, count, color in segments:
        if count <= 0:
            continue
        length = count / chart_total * circumference
        gap = max(circumference - length, 0.0)
        circles.append(
            f'<circle cx="60" cy="60" r="{radius}" fill="none" stroke="{color}" stroke-width="16" '
            f'stroke-dasharray="{length:.4f} {gap:.4f}" stroke-dashoffset="{-offset:.4f}" '
            f'transform="rotate(-90 60 60)"><title>{count} {esc(name)}</title></circle>'
        )
        offset += length
    if not circles:
        circles.append(
            f'<circle cx="60" cy="60" r="{radius}" fill="none" stroke="#e4e7ec" stroke-width="16"/>'
        )
    return (
        '<svg class="donut-svg" viewBox="0 0 120 120" role="img" aria-label="Check status distribution">'
        + "".join(circles)
        + f'<text x="60" y="58" text-anchor="middle" font-size="23" font-weight="800" fill="#101828">{total}</text>'
        + '<text x="60" y="74" text-anchor="middle" font-size="9" font-weight="600" fill="#667085">CHECKS</text>'
        + "</svg>"
    )


def line_chart_svg(
    actual: Sequence[dict[str, Any]],
    predicted: dict[str, Any] | None,
    color: str,
    gradient_id: str,
    axis_suffix: str = "",
    y_max_fixed: float | None = None,
) -> str:
    points = []
    for index, item in enumerate(actual):
        value = number(item.get("value"))
        if value is None:
            continue
        points.append(
            {
                "index": len(points),
                "label": str(item.get("label") or f"run {index + 1}"),
                "value": value,
                "tooltip": str(item.get("tooltip") or ""),
            }
        )
    predicted_point = None
    if predicted is not None:
        value = number(predicted.get("value"))
        if value is not None:
            predicted_point = {
                "index": len(points),
                "label": str(predicted.get("label") or "next"),
                "value": value,
                "tooltip": str(predicted.get("tooltip") or "Predicted next run"),
            }

    all_values = [point["value"] for point in points]
    if predicted_point is not None:
        all_values.append(predicted_point["value"])
    if not all_values:
        return '<div class="chart-empty">No telemetry recorded yet for this metric.</div>'

    width, height = 600, 236
    left, right, top, bottom = 54, 18, 18, 38
    plot_width = width - left - right
    plot_height = height - top - bottom
    y_min = 0.0
    max_value = max(all_values + [0.0])
    if y_max_fixed is not None:
        y_max = max(y_max_fixed, max_value * 1.06)
    else:
        y_max = max_value * 1.16 if max_value > 0 else 1.0
    if y_max <= y_min:
        y_max = y_min + 1.0

    point_count = len(points) + (1 if predicted_point is not None else 0)

    def x_at(index: int) -> float:
        if point_count <= 1:
            return left + plot_width / 2
        return left + plot_width * index / (point_count - 1)

    def y_at(value: float) -> float:
        return top + plot_height * (1.0 - (value - y_min) / (y_max - y_min))

    parts: list[str] = [
        f'<svg class="chart-svg" viewBox="0 0 {width} {height}" role="img" aria-label="Trend chart">',
        f'<defs><linearGradient id="{esc(gradient_id)}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{color}" stop-opacity="0.24"/>'
        f'<stop offset="100%" stop-color="{color}" stop-opacity="0"/></linearGradient></defs>',
    ]

    # Horizontal grid and y-axis labels.
    for step in range(5):
        value = y_min + (y_max - y_min) * step / 4.0
        y = y_at(value)
        parts.append(
            f'<line x1="{left}" y1="{y:.2f}" x2="{width - right}" y2="{y:.2f}" '
            'stroke="#eaecf0" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 8}" y="{y + 3.5:.2f}" text-anchor="end" font-size="10" fill="#667085">'
            f'{esc(fmt_compact(value))}{esc(axis_suffix)}</text>'
        )

    # X-axis tick labels, thinned out when there are many runs.
    labels: list[tuple[int, str]] = [(point["index"], point["label"]) for point in points]
    if predicted_point is not None:
        labels.append((predicted_point["index"], predicted_point["label"]))
    if len(labels) <= 5:
        tick_labels = labels
    else:
        wanted = {0, len(labels) - 1}
        for fraction in (0.25, 0.5, 0.75):
            wanted.add(round((len(labels) - 1) * fraction))
        tick_labels = [labels[index] for index in sorted(wanted)]
    for index, label in tick_labels:
        x = x_at(index)
        if point_count <= 1:
            anchor = "middle"
        elif index == 0:
            anchor = "start"
        elif index == point_count - 1:
            anchor = "end"
        else:
            anchor = "middle"
        parts.append(
            f'<text x="{x:.2f}" y="{height - 12}" text-anchor="{anchor}" font-size="10" '
            f'fill="#667085">{esc(label)}</text>'
        )

    # Actual series: area, line and points.
    if points:
        coords = [(x_at(point["index"]), y_at(point["value"])) for point in points]
        line_path = " ".join(
            (f"M {x:.2f} {y:.2f}" if index == 0 else f"L {x:.2f} {y:.2f}")
            for index, (x, y) in enumerate(coords)
        )
        baseline = top + plot_height
        area_path = (
            f"{line_path} L {coords[-1][0]:.2f} {baseline:.2f} L {coords[0][0]:.2f} {baseline:.2f} Z"
        )
        parts.append(f'<path d="{area_path}" fill="url(#{esc(gradient_id)})"/>')
        if len(coords) > 1:
            parts.append(
                f'<path d="{line_path}" fill="none" stroke="{color}" stroke-width="2.6" '
                'stroke-linejoin="round" stroke-linecap="round"/>'
            )
        for point, (x, y) in zip(points, coords):
            parts.append(
                f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4.2" fill="#ffffff" stroke="{color}" '
                f'stroke-width="2.4"><title>{esc(point["tooltip"])}</title></circle>'
            )

    # Forecast point connected by a dashed segment.
    if predicted_point is not None:
        px = x_at(predicted_point["index"])
        py = y_at(predicted_point["value"])
        if points:
            lx = x_at(points[-1]["index"])
            ly = y_at(points[-1]["value"])
            parts.append(
                f'<line x1="{lx:.2f}" y1="{ly:.2f}" x2="{px:.2f}" y2="{py:.2f}" '
                f'stroke="{color}" stroke-width="2.2" stroke-dasharray="5 5" opacity="0.8"/>'
            )
        parts.append(
            f'<rect x="{px - 5:.2f}" y="{py - 5:.2f}" width="10" height="10" rx="1.5" '
            f'transform="rotate(45 {px:.2f} {py:.2f})" fill="#ffffff" stroke="{color}" '
            f'stroke-width="2.2" stroke-dasharray="2 2"><title>{esc(predicted_point["tooltip"])}</title></rect>'
        )

    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Report sections
# ---------------------------------------------------------------------------


def kpi_card(label: str, value: str, sub: str, icon_name: str, tone: str) -> str:
    return (
        f'<div class="kpi-card kpi-{esc(tone)}">'
        f'<div class="kpi-top"><span class="kpi-icon">{icon(icon_name)}</span>'
        f'<span class="kpi-label">{esc(label)}</span></div>'
        f'<div class="kpi-value">{esc(value)}</div>'
        f'<div class="kpi-sub">{esc(sub)}</div>'
        "</div>"
    )


def build_kpis(report: dict[str, Any]) -> str:
    current = report.get("current") or {}
    regression = report.get("regression") or {}
    test = report.get("test") or {}
    upcoming = report.get("upcoming_requests") or {}
    req = current.get("requests") if isinstance(current.get("requests"), dict) else None

    total = current.get("total", 0)
    passed = current.get("passed", 0)
    failed = current.get("failed", 0)
    skipped = current.get("skipped", 0)
    pass_rate = current.get("pass_rate")

    cards = [
        kpi_card(
            "Total checks",
            fmt_num(total),
            f"{fmt_num(passed)} passed · {fmt_num(failed)} failed · {fmt_num(skipped)} skipped",
            "layers",
            "blue",
        ),
        kpi_card(
            "Pass rate",
            f"{fmt_num(pass_rate, 1)}%" if current else "n/a",
            "Current run" if current else "No current result",
            "target",
            "green" if current and failed == 0 and skipped == 0 else "amber",
        ),
        kpi_card(
            "Failed",
            fmt_num(failed),
            "Checks needing attention" if failed else "No failed checks",
            "x",
            "red" if failed else "green",
        ),
        kpi_card(
            "Skipped",
            fmt_num(skipped),
            "Dependent checks not run" if skipped else "Full coverage",
            "skip",
            "amber" if skipped else "green",
        ),
        kpi_card(
            "HTTP requests",
            fmt_num(req.get("total")) if req else "n/a",
            (
                f"{fmt_num(req.get('failed'))} failed · {fmt_num(req.get('total_ms'), 2)} ms total"
                if req
                else "Telemetry unavailable"
            ),
            "activity",
            "violet",
        ),
        kpi_card(
            "Mean request latency",
            f"{fmt_num(req.get('mean_ms'), 2)} ms" if req else "n/a",
            (
                f"Next predicted: {fmt_num((upcoming.get('mean_request_ms') or {}).get('predicted_next'), 2)} ms"
                if (upcoming.get("mean_request_ms") or {}).get("predicted_next") is not None
                else "Needs request telemetry"
            ),
            "clock",
            "orange",
        ),
        kpi_card(
            "Run duration",
            fmt_duration(current.get("duration_ms") or test.get("duration_ms")),
            (
                f"Next predicted: {fmt_duration((upcoming.get('duration_ms') or {}).get('predicted_next'))}"
                if (upcoming.get("duration_ms") or {}).get("predicted_next") is not None
                else "Wall-clock execution time"
            ),
            "timer",
            "cyan",
        ),
    ]

    reg_status = regression.get("status")
    if reg_status == "regression":
        cards.append(
            kpi_card(
                "Regression",
                "Detected",
                f"{len(regression.get('regressions') or [])} change(s) vs baseline",
                "compare",
                "red",
            )
        )
    elif reg_status == "no_regression":
        cards.append(
            kpi_card(
                "Regression",
                "None",
                f"Baseline: {fmt_num((report.get('baseline') or {}).get('passed'))}/"
                f"{fmt_num((report.get('baseline') or {}).get('total'))} passed",
                "compare",
                "green",
            )
        )
    elif reg_status == "baseline_missing":
        cards.append(
            kpi_card(
                "Regression",
                "First run",
                "Saved as comparison baseline",
                "compare",
                "slate",
            )
        )
    else:
        cards.append(
            kpi_card(
                "Regression",
                "Unavailable",
                "No valid comparison",
                "compare",
                "amber",
            )
        )

    return '<div class="kpi-grid">' + "".join(cards) + "</div>"


def build_hero(report: dict[str, Any]) -> str:
    current = report.get("current")
    test = report.get("test") or {}
    baseline = report.get("baseline")
    status = report.get("status", "unknown")
    tone = {"passed": "green", "failed": "red", "error": "amber"}.get(status, "blue")
    hero_icon = {"passed": "check", "failed": "x", "error": "alert"}.get(status, "info")
    headline = {
        "passed": "Test run passed",
        "failed": "Test run failed",
        "error": "Test run could not be completed",
    }.get(status, "Test report")
    if current:
        summary = (
            f"{fmt_num(current.get('passed'))} of {fmt_num(current.get('total'))} checks passed "
            f"in <strong>{esc(report.get('mode'))}</strong> mode"
        )
        if current.get("failed") or current.get("skipped"):
            summary += (
                f" · {fmt_num(current.get('failed'))} failed · {fmt_num(current.get('skipped'))} skipped"
            )
    else:
        summary = esc(test.get("error") or "No current raw report was available.")

    chips = [
        f'<span class="chip">{icon("clock", "icon-sm")} {esc(report.get("generated_at") or "unknown time")}</span>',
        f'<span class="chip">{icon("grid", "icon-sm")} Mode: {esc(report.get("mode") or "unknown")}</span>',
    ]
    if baseline:
        chips.append(
            f'<span class="chip">{icon("history", "icon-sm")} Baseline: '
            f'{fmt_num(baseline.get("passed"))}/{fmt_num(baseline.get("total"))} passed '
            f'({esc(short_time(baseline.get("timestamp")))})</span>'
        )
    else:
        chips.append(f'<span class="chip">{icon("history", "icon-sm")} No baseline yet</span>')
    if test.get("exit_code") is not None:
        chips.append(
            f'<span class="chip">{icon("file", "icon-sm")} CLI exit code: {esc(test.get("exit_code"))}</span>'
        )

    return (
        f'<div class="hero hero-{tone}">'
        f'<div class="hero-icon">{icon(hero_icon)}</div>'
        f'<div class="hero-body"><div class="hero-kicker">Fieldwork deployed conformance</div>'
        f'<h1>{esc(headline)}</h1><p>{summary}</p>'
        f'<div class="chip-row">{"".join(chips)}</div></div>'
        f'<div class="hero-status">{status_pill(status if status in ("passed", "failed", "error") else "failed", status.upper())}</div>'
        "</div>"
    )


def service_breakdown(operations: dict[str, Any]) -> dict[str, dict[str, int]]:
    groups: dict[str, dict[str, int]] = defaultdict(
        lambda: {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
    )
    for row in operations.values():
        if not isinstance(row, dict):
            continue
        service = row.get("service")
        name = str(service) if isinstance(service, str) and service else "general"
        status = row.get("status")
        if status not in ("passed", "failed", "skipped"):
            status = "failed"
        groups[name][status] += 1
        groups[name]["total"] += 1
    return dict(groups)


def build_distribution_card(current: dict[str, Any] | None) -> str:
    if not current:
        return (
            '<div class="card"><div class="card-head"><h3>Status distribution</h3></div>'
            '<div class="chart-empty">No current results to chart.</div></div>'
        )
    passed = int(number(current.get("passed")) or 0)
    failed = int(number(current.get("failed")) or 0)
    skipped = int(number(current.get("skipped")) or 0)
    total = int(number(current.get("total")) or (passed + failed + skipped))
    rows = []
    for name, count in (("passed", passed), ("failed", failed), ("skipped", skipped)):
        percent = (count / total * 100.0) if total else 0.0
        rows.append(
            f'<div class="legend-row"><span class="legend-dot" style="background:{STATUS_COLORS[name]}"></span>'
            f'<span class="legend-name">{STATUS_LABELS[name]}</span>'
            f'<span class="legend-value">{fmt_num(count)}</span>'
            f'<span class="legend-percent">{percent:.1f}%</span></div>'
        )
    return (
        '<div class="card distribution-card"><div class="card-head"><div>'
        '<h3>Status distribution</h3><p class="card-sub">Checks by outcome for the current run</p>'
        '</div></div>'
        f'<div class="distribution-body"><div class="donut-wrap">{donut_svg(passed, failed, skipped, total)}</div>'
        f'<div class="legend-list">{"".join(rows)}'
        f'<div class="legend-total"><span>Pass rate</span><strong>{fmt_num(current.get("pass_rate"), 1)}%</strong></div>'
        "</div></div></div>"
    )


def build_service_card(current: dict[str, Any] | None) -> str:
    operations = (current or {}).get("operations") or {}
    groups = service_breakdown(operations) if isinstance(operations, dict) else {}
    if not groups:
        return (
            '<div class="card"><div class="card-head"><h3>Checks by service</h3></div>'
            '<div class="chart-empty">No operations to chart.</div></div>'
        )
    ordered = sorted(groups.items(), key=lambda item: (-item[1]["failed"], -item[1]["total"], item[0]))
    rows: list[str] = []
    for service, stats in ordered:
        total = stats["total"]
        parts: list[str] = []
        for status in ("passed", "failed", "skipped"):
            count = stats[status]
            if count <= 0:
                continue
            width = count / total * 100.0 if total else 0.0
            parts.append(
                f'<span class="bar-segment bar-{status}" style="width:{width:.3f}%" '
                f'title="{esc(service)}: {count} {status}"></span>'
            )
        detail = f"{stats['passed']} passed"
        if stats["failed"]:
            detail += f" · {stats['failed']} failed"
        if stats["skipped"]:
            detail += f" · {stats['skipped']} skipped"
        rows.append(
            f'<div class="service-row"><div class="service-meta"><span class="service-name">{esc(service)}</span>'
            f'<span class="service-count">{total} check{"s" if total != 1 else ""}</span></div>'
            f'<div class="bar-track" title="{esc(detail)}">{"".join(parts)}</div>'
            f'<div class="service-total">{stats["passed"]}<span>/{total}</span></div></div>'
        )
    legend = (
        '<div class="mini-legend">'
        f'<span><i style="background:{STATUS_COLORS["passed"]}"></i>Passed</span>'
        f'<span><i style="background:{STATUS_COLORS["failed"]}"></i>Failed</span>'
        f'<span><i style="background:{STATUS_COLORS["skipped"]}"></i>Skipped</span>'
        "</div>"
    )
    return (
        '<div class="card service-card"><div class="card-head"><div>'
        '<h3>Checks by service</h3><p class="card-sub">Pass / fail distribution across services</p>'
        f'</div>{legend}</div><div class="service-list">{"".join(rows)}</div></div>'
    )


def trend_card(
    title: str,
    subtitle: str,
    svg: str,
    stats: Sequence[tuple[str, str]],
    show_legend: bool,
    predicted: bool,
) -> str:
    stats_html = "".join(
        f'<div class="stat-mini"><span>{esc(label)}</span><strong>{esc(value)}</strong></div>'
        for label, value in stats
    )
    legend = ""
    if show_legend:
        legend = '<div class="chart-legend"><span><i class="dot"></i>Actual</span>'
        if predicted:
            legend += '<span><i class="dot predicted"></i>Predicted next run</span>'
        legend += "</div>"
    return (
        f'<div class="card chart-card"><div class="chart-head"><div><h3>{esc(title)}</h3>'
        f'<p class="card-sub">{esc(subtitle)}</p></div><div class="chart-stats">{stats_html}</div>'
        f"</div>{legend}{svg}</div>"
    )


def build_trends(report: dict[str, Any]) -> str:
    upcoming = report.get("upcoming_requests") or {}
    samples = upcoming.get("samples") or []
    if not isinstance(samples, list):
        samples = []

    def sample_label(sample: dict[str, Any], index: int) -> str:
        return short_time(sample.get("timestamp")) or f"run {index + 1}"

    def forecast_point(forecast: dict[str, Any], label: str, formatter: Callable[[Any], str]) -> dict[str, Any] | None:
        value = number(forecast.get("predicted_next"))
        if value is None:
            return None
        return {"label": label, "value": value, "tooltip": f"Predicted next run: {formatter(value)}"}

    # Pass rate across the window (no forecast).
    pass_points = []
    for index, sample in enumerate(samples):
        value = number(sample.get("pass_rate"))
        if value is None:
            continue
        pass_points.append(
            {
                "label": sample_label(sample, index),
                "value": value,
                "tooltip": f"{sample.get('timestamp')}: {fmt_num(value, 1)}% passed",
            }
        )
    pass_svg = line_chart_svg(
        pass_points,
        None,
        "#16a34a",
        "grad-pass-rate",
        axis_suffix="%",
        y_max_fixed=100.0,
    )
    last_pass = pass_points[-1]["value"] if pass_points else None
    pass_stats = [
        ("Runs shown", str(len(samples))),
        ("Latest", f"{fmt_num(last_pass, 1)}%" if last_pass is not None else "n/a"),
    ]

    metric_cards = [
        (
            "HTTP requests per run",
            "Total HTTP requests made by the CLI in each recorded run",
            "requests_total",
            "requests_per_run",
            "#2563eb",
            "grad-requests",
            "requests",
            lambda value: f"{fmt_num(value, 1)} requests",
            True,
            "requests",
        ),
        (
            "Mean request latency",
            "Average round-trip time per HTTP request, in milliseconds",
            "mean_request_ms",
            "mean_request_ms",
            "#ea580c",
            "grad-latency",
            "ms",
            lambda value: f"{fmt_num(value, 1)} ms",
            False,
            "requests",
        ),
        (
            "Run duration",
            "Wall-clock time of the full CLI run, in milliseconds",
            "duration_ms",
            "duration_ms",
            "#0891b2",
            "grad-duration",
            "ms",
            lambda value: fmt_duration(value),
            False,
            "duration",
        ),
    ]

    cards = [
        trend_card(
            "Pass rate over recent runs",
            "Percentage of checks passing in each recorded run",
            pass_svg,
            pass_stats,
            show_legend=bool(pass_points),
            predicted=False,
        )
    ]

    for title, subtitle, sample_key, forecast_key, color, gradient, unit, formatter, suffix, _ in metric_cards:
        actual_points = []
        for index, sample in enumerate(samples):
            value = number(sample.get(sample_key))
            if value is None:
                continue
            actual_points.append(
                {
                    "label": sample_label(sample, index),
                    "value": value,
                    "tooltip": f"{sample.get('timestamp')}: {formatter(value)}",
                }
            )
        forecast = upcoming.get(forecast_key) or {}
        predicted = forecast_point(forecast, "next", formatter)
        svg = line_chart_svg(
            actual_points,
            predicted,
            color,
            gradient,
            axis_suffix="%" if unit == "%" else "",
        )
        stats = [
            ("Historical mean", formatter(forecast.get("mean")) if forecast.get("mean") is not None else "n/a"),
            ("Next run", formatter(forecast.get("predicted_next")) if forecast.get("predicted_next") is not None else "n/a"),
        ]
        cards.append(
            trend_card(title, subtitle, svg, stats, show_legend=bool(actual_points or predicted), predicted=predicted is not None)
        )

    notes = upcoming.get("notes") or []
    notes_html = ""
    if notes:
        notes_html = '<div class="info-banner">' + "".join(f"<span>{icon('info', 'icon-sm')} {esc(note)}</span>" for note in notes) + "</div>"
    return "".join(cards) + notes_html


def build_forecast(report: dict[str, Any]) -> str:
    upcoming = report.get("upcoming_requests") or {}
    definitions = [
        (
            "HTTP requests per run",
            "activity",
            "#2563eb",
            upcoming.get("requests_per_run") or {},
            lambda value: fmt_num(value, 2),
            " requests",
        ),
        (
            "Mean request latency",
            "clock",
            "#ea580c",
            upcoming.get("mean_request_ms") or {},
            lambda value: fmt_num(value, 2),
            " ms",
        ),
        (
            "Run duration",
            "timer",
            "#0891b2",
            upcoming.get("duration_ms") or {},
            lambda value: fmt_duration(value),
            "",
        ),
    ]
    cards: list[str] = []
    for title, icon_name, color, forecast, formatter, suffix in definitions:
        sample_count = int(number(forecast.get("sample_count")) or 0)
        regression = forecast.get("regression") if isinstance(forecast.get("regression"), dict) else None
        method = "Linear regression" if regression else ("Mean fallback" if sample_count else "No samples")
        slope = regression.get("slope") if regression else None
        r_squared = regression.get("r_squared") if regression else None
        predicted_value = forecast.get("predicted_next")
        predicted_text = formatter(predicted_value) + suffix if predicted_value is not None else "n/a"
        mean_text = formatter(forecast.get("mean")) + suffix if forecast.get("mean") is not None else "n/a"
        cards.append(
            f'<div class="forecast-card" style="--accent:{color}">'
            f'<div class="forecast-top"><span class="forecast-icon">{icon(icon_name)}</span>'
            f'<div><div class="forecast-title">{esc(title)}</div>'
            f'<span class="forecast-method">{esc(method)}</span></div></div>'
            f'<div class="forecast-value">{esc(predicted_text)}</div>'
            f'<div class="forecast-caption">Predicted value for the next run</div>'
            f'<div class="forecast-meta">'
            f'<div><span>Historical mean</span><strong>{esc(mean_text)}</strong></div>'
            f'<div><span>Samples</span><strong>{sample_count}</strong></div>'
            f'<div><span>Slope / run</span><strong>{esc(fmt_signed(slope, 2)) if slope is not None else "n/a"}</strong></div>'
            f'<div><span>R² fit</span><strong>{esc(fmt_num(r_squared, 3)) if r_squared is not None else "n/a"}</strong></div>'
            "</div></div>"
        )
    notes = upcoming.get("notes") or []
    notes_html = (
        '<div class="info-banner">' + "".join(f"<span>{icon('info', 'icon-sm')} {esc(note)}</span>" for note in notes) + "</div>"
        if notes
        else ""
    )
    return (
        '<p class="section-lead">The forecast uses a least-squares linear trend over the last '
        f'{esc(upcoming.get("window", 0))} <code>{esc(upcoming.get("mode"))}</code> run(s) with telemetry. '
        "It is an estimate, not a guarantee.</p>"
        f'<div class="forecast-grid">{"".join(cards)}</div>{notes_html}'
    )


def delta_chip(label: str, value: Any, tone: str, formatter: Callable[[Any], str]) -> str:
    trend = "flat"
    numeric = number(value)
    if numeric is not None and numeric > 0:
        trend = "up"
    elif numeric is not None and numeric < 0:
        trend = "down"
    return (
        f'<div class="delta-chip delta-{esc(tone)}"><span>{esc(label)}</span>'
        f'<strong>{esc(formatter(value))}</strong><i class="trend-{trend}"></i></div>'
    )


def build_regression(report: dict[str, Any]) -> str:
    regression = report.get("regression") or {}
    baseline = report.get("baseline")
    status = regression.get("status", "unavailable")
    if status == "baseline_missing":
        return (
            '<div class="info-banner banner-blue">'
            f'{icon("info", "icon-sm")} <span>{esc((regression.get("reasons") or ["No baseline yet; this run becomes the baseline."])[0])}</span>'
            "</div>"
        )
    if not baseline:
        reasons = regression.get("reasons") or ["No valid comparison is available."]
        return (
            '<div class="info-banner banner-amber">'
            + "".join(f'<span>{icon("alert", "icon-sm")} {esc(reason)}</span>' for reason in reasons)
            + "</div>"
        )

    banner_tone = "banner-red" if status == "regression" else "banner-green"
    banner_icon = "alert" if status == "regression" else "check"
    banner_title = "Regression detected" if status == "regression" else "No regressions detected"
    reasons = regression.get("reasons") or []
    reasons_html = "".join(f"<span>{esc(reason)}</span>" for reason in reasons)
    source = baseline.get("source") or "history"
    baseline_line = (
        f'Baseline: <strong>{fmt_num(baseline.get("passed"))}/{fmt_num(baseline.get("total"))} passed</strong> '
        f'· mode <code>{esc(baseline.get("mode"))}</code> · {esc(baseline.get("timestamp") or "unknown time")} '
        f'· from {esc(source)} <code>{esc(baseline.get("path") or "n/a")}</code>'
    )

    deltas = regression.get("deltas") or {}
    chips = [
        delta_chip("Passed", deltas.get("passed"), "green" if (number(deltas.get("passed")) or 0) >= 0 else "red", lambda v: fmt_signed(v)),
        delta_chip("Failed", deltas.get("failed"), "red" if (number(deltas.get("failed")) or 0) > 0 else "green", lambda v: fmt_signed(v)),
        delta_chip("Skipped", deltas.get("skipped"), "amber" if (number(deltas.get("skipped")) or 0) > 0 else "green", lambda v: fmt_signed(v)),
        delta_chip("Total", deltas.get("total"), "blue", lambda v: fmt_signed(v)),
        delta_chip("Pass rate", deltas.get("pass_rate_points"), "green" if (number(deltas.get("pass_rate_points")) or 0) >= 0 else "red", lambda v: fmt_signed(v, 2, " pts")),
    ]
    if deltas.get("requests_total") is not None:
        chips.append(delta_chip("Requests", deltas.get("requests_total"), "violet", lambda v: fmt_signed(v)))
    if deltas.get("mean_request_ms") is not None:
        chips.append(delta_chip("Mean latency", deltas.get("mean_request_ms"), "orange", lambda v: fmt_signed(v, 2, " ms")))

    sections: list[str] = []

    def change_table(title: str, entries: Sequence[dict[str, Any]], kind: str) -> None:
        if not entries:
            return
        rows: list[str] = []
        for item in entries:
            operation = item.get("operation")
            before = item.get("from", item.get("baseline_status"))
            after = item.get("to", item.get("status"))
            detail = item.get("reason") or item.get("error") or ""
            before_html = status_pill(str(before)) if before else '<span class="muted">—</span>'
            if kind == "removed":
                after_html = '<span class="pill pill-skipped">Removed</span>'
            elif after:
                after_html = status_pill(str(after))
            else:
                after_html = '<span class="muted">—</span>'
            rows.append(
                f'<tr><td class="mono">{esc(operation)}</td><td>{before_html}</td><td>{after_html}</td>'
                f'<td class="detail-cell">{esc(detail)}</td></tr>'
            )
        sections.append(
            f'<div class="table-block"><h4>{esc(title)} <span class="count-badge">{len(entries)}</span></h4>'
            '<div class="table-scroll"><table class="data-table"><thead><tr>'
            '<th>Operation</th><th>Baseline</th><th>Current</th><th>Detail</th>'
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div></div>'
        )

    change_table("Regressions", regression.get("regressions") or [], "regression")
    change_table("Fixed or improved", regression.get("improvements") or [], "improvement")
    change_table("New checks", regression.get("new_operations") or [], "new")
    change_table("Removed checks", regression.get("removed_operations") or [], "removed")

    reported = {
        (item.get("operation"), item.get("from"), item.get("to"))
        for item in (regression.get("regressions") or []) + (regression.get("improvements") or [])
    }
    other_changes = [
        item
        for item in (regression.get("status_changes") or [])
        if (item.get("operation"), item.get("from"), item.get("to")) not in reported
    ]
    change_table("Other status changes", other_changes, "other")

    return (
        f'<div class="regression-banner {banner_tone}"><div class="regression-banner-icon">{icon(banner_icon)}</div>'
        f'<div><strong>{esc(banner_title)}</strong>{reasons_html}</div></div>'
        f'<p class="baseline-line">{baseline_line}</p>'
        f'<div class="delta-grid">{"".join(chips)}</div>'
        f'{"".join(sections)}'
    )


def build_checks(report: dict[str, Any]) -> str:
    current = report.get("current")
    if not current:
        return '<div class="chart-empty">No operation results are available for the current run.</div>'
    operations = current.get("operations") or {}
    if not isinstance(operations, dict) or not operations:
        return '<div class="chart-empty">The current report contains no operations.</div>'
    groups = service_breakdown(operations)
    grouped_ops: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for key, row in operations.items():
        if not isinstance(row, dict):
            continue
        service = row.get("service")
        name = str(service) if isinstance(service, str) and service else "general"
        grouped_ops[name].append((str(key), row))
    ordered_services = sorted(
        grouped_ops,
        key=lambda name: (-groups[name]["failed"], -groups[name]["total"], name),
    )
    severity = {"failed": 0, "skipped": 1, "passed": 2}
    group_html: list[str] = []
    for service in ordered_services:
        stats = groups[service]
        rows_html: list[str] = []
        for operation, row in sorted(
            grouped_ops[service],
            key=lambda item: (severity.get(item[1].get("status"), 0), item[0]),
        ):
            status = row.get("status") if row.get("status") in ("passed", "failed", "skipped") else "failed"
            error = row.get("error")
            search_text = f"{operation} {service} {status} {error or ''}".lower()
            detail = f'<div class="check-error">{esc(error)}</div>' if error else ""
            rows_html.append(
                f'<div class="check-row check-{esc(status)}" data-status="{esc(status)}" '
                f'data-search="{esc(search_text)}">'
                f'<span class="check-status-icon status-{esc(status)}">{icon(status_icon(status), "icon-sm")}</span>'
                f'<div class="check-main"><div class="check-name">{esc(operation)}</div>{detail}</div>'
                f'<span class="check-service">{esc(service)}</span>'
                f'{status_pill(status)}</div>'
            )
        counts = f"{stats['passed']} passed"
        if stats["failed"]:
            counts += f" · {stats['failed']} failed"
        if stats["skipped"]:
            counts += f" · {stats['skipped']} skipped"
        group_html.append(
            f'<div class="check-group" data-service="{esc(service)}">'
            f'<div class="check-group-head"><div class="group-title"><span class="service-dot"></span>'
            f'<h4>{esc(service)}</h4><span class="group-count">{stats["total"]} checks</span></div>'
            f'<span class="group-summary">{esc(counts)}</span></div>'
            f'<div class="check-group-body">{"".join(rows_html)}</div></div>'
        )
    total = current.get("total", len(operations))
    passed = current.get("passed", 0)
    failed = current.get("failed", 0)
    skipped = current.get("skipped", 0)
    return (
        '<div class="filter-bar">'
        '<div class="search-wrap">'
        f'{icon("target", "icon-sm")}<input id="check-search" type="search" placeholder="Search checks, services or errors…" aria-label="Search checks">'
        "</div>"
        '<div class="filter-buttons" role="group" aria-label="Filter by status">'
        f'<button type="button" class="filter-btn active" data-filter="all">All <b>{total}</b></button>'
        f'<button type="button" class="filter-btn filter-passed" data-filter="passed">Passed <b>{passed}</b></button>'
        f'<button type="button" class="filter-btn filter-failed" data-filter="failed">Failed <b>{failed}</b></button>'
        f'<button type="button" class="filter-btn filter-skipped" data-filter="skipped">Skipped <b>{skipped}</b></button>'
        "</div>"
        f'<span class="filter-count" id="visible-count">{total} of {total} checks</span>'
        "</div>"
        f'<div id="check-groups">{"".join(group_html)}</div>'
        '<div id="checks-empty" class="chart-empty" hidden>No checks match the current filter.</div>'
    )


def build_history(report: dict[str, Any]) -> str:
    upcoming = report.get("upcoming_requests") or {}
    samples = upcoming.get("samples") or []
    history = report.get("history") or {}
    if not samples:
        return '<div class="chart-empty">No run history samples are available yet.</div>'
    rows: list[str] = []
    for sample in reversed(samples):
        passed = int(number(sample.get("passed")) or 0)
        failed = int(number(sample.get("failed")) or 0)
        skipped = int(number(sample.get("skipped")) or 0)
        total = int(number(sample.get("total")) or (passed + failed + skipped))
        status = "passed" if failed == 0 and skipped == 0 and total > 0 else "failed"
        rows.append(
            "<tr>"
            f'<td class="mono">{esc(sample.get("timestamp") or "n/a")}</td>'
            f'<td>{status_pill(status)}</td>'
            f'<td class="num">{passed}/{total}</td>'
            f'<td class="num">{fmt_num(sample.get("pass_rate"), 1)}%</td>'
            f'<td class="num">{fmt_num(sample.get("requests_total"))}</td>'
            f'<td class="num">{fmt_num(sample.get("mean_request_ms"), 2)} ms</td>'
            f'<td class="num">{fmt_duration(sample.get("duration_ms"))}</td>'
            "</tr>"
        )
    meta = (
        f'Showing the last {len(samples)} run(s) in the {esc(upcoming.get("mode"))} forecast window. '
        f'Total recorded runs in history: {esc(history.get("runs_in_history", len(samples)))} '
        f'({esc(history.get("mode_runs_in_history", len(samples)))} in this mode).'
    )
    return (
        f'<p class="section-lead">{meta} History file: <code>{esc(history.get("path") or "reports/history.jsonl")}</code></p>'
        '<div class="table-scroll"><table class="data-table history-table"><thead><tr>'
        '<th>Run timestamp</th><th>Outcome</th><th>Passed</th><th>Pass rate</th>'
        '<th>HTTP requests</th><th>Mean latency</th><th>Duration</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


# ---------------------------------------------------------------------------
# Document shell, CSS and JavaScript
# ---------------------------------------------------------------------------


CSS = r"""
:root {
  --bg: #f4f6fb;
  --panel: #ffffff;
  --ink: #101828;
  --muted: #667085;
  --line: #e4e7ec;
  --soft: #f8fafc;
  --sidebar: #111827;
  --sidebar-soft: #1f2937;
  --green: #16a34a;
  --green-soft: #ecfdf3;
  --red: #dc2626;
  --red-soft: #fef3f2;
  --amber: #d97706;
  --amber-soft: #fffaeb;
  --blue: #2563eb;
  --blue-soft: #eff6ff;
  --violet: #7c3aed;
  --violet-soft: #f5f3ff;
  --orange: #ea580c;
  --orange-soft: #fff7ed;
  --cyan: #0891b2;
  --cyan-soft: #ecfeff;
  --shadow: 0 1px 2px rgba(16, 24, 40, .05), 0 8px 24px rgba(16, 24, 40, .05);
  --radius: 16px;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
html { scroll-behavior: smooth; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  font-size: 14px;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3, h4 { margin: 0; line-height: 1.2; letter-spacing: -.02em; }
p { margin: 0; }
code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
  font-size: .9em;
  background: #f2f4f7;
  color: #344054;
  border-radius: 5px;
  padding: 1px 5px;
  word-break: break-all;
}
.icon { width: 20px; height: 20px; flex: 0 0 auto; }
.icon-sm { width: 14px; height: 14px; }
.muted { color: var(--muted); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }

.layout { min-height: 100vh; display: flex; }
.sidebar {
  width: 232px;
  flex: 0 0 232px;
  background: linear-gradient(180deg, #0f172a 0%, #111827 55%, #0b1220 100%);
  color: #e5e7eb;
  position: sticky;
  top: 0;
  height: 100vh;
  padding: 24px 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 24px;
  z-index: 10;
}
.brand { display: flex; align-items: center; gap: 11px; padding: 0 6px; }
.brand-mark {
  width: 38px; height: 38px; border-radius: 11px;
  display: grid; place-items: center;
  background: linear-gradient(135deg, #38bdf8, #6366f1 60%, #a855f7);
  color: #fff; font-weight: 800; font-size: 18px;
  box-shadow: 0 6px 18px rgba(99, 102, 241, .4);
}
.brand-title { font-weight: 700; font-size: 14px; color: #fff; }
.brand-sub { font-size: 11px; color: #9ca3af; margin-top: 2px; }
.nav { display: flex; flex-direction: column; gap: 4px; }
.nav a {
  display: flex; align-items: center; gap: 11px;
  padding: 10px 12px; border-radius: 10px;
  color: #cbd5e1; text-decoration: none; font-size: 13px; font-weight: 500;
  transition: background .15s, color .15s;
}
.nav a:hover { background: rgba(255,255,255,.07); color: #fff; }
.nav a.active { background: rgba(99, 102, 241, .24); color: #fff; box-shadow: inset 0 0 0 1px rgba(129, 140, 248, .25); }
.nav .icon { width: 18px; height: 18px; opacity: .9; }
.sidebar-footer {
  margin-top: auto; border-top: 1px solid rgba(255,255,255,.09); padding: 16px 6px 0;
  font-size: 11px; color: #9ca3af; display: flex; flex-direction: column; gap: 5px; word-break: break-word;
}
.sidebar-footer strong { color: #e5e7eb; font-weight: 600; }

.main { flex: 1 1 auto; min-width: 0; padding: 26px 30px 44px; max-width: 1500px; }
.topbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 20px; }
.crumbs { color: var(--muted); font-size: 12px; display: flex; align-items: center; gap: 7px; }
.crumbs strong { color: var(--ink); font-weight: 600; }
.topbar-right { display: flex; align-items: center; gap: 10px; }
.section { margin-top: 32px; scroll-margin-top: 18px; }
.section-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; margin-bottom: 14px; }
.section-head h2 { font-size: 20px; }
.section-lead { color: var(--muted); font-size: 13px; margin-bottom: 14px; max-width: 980px; }

.hero {
  display: flex; align-items: center; gap: 20px;
  background: var(--panel); border: 1px solid var(--line); border-radius: 20px;
  padding: 24px 26px; box-shadow: var(--shadow); position: relative; overflow: hidden;
}
.hero::before { content: ""; position: absolute; inset: 0 auto 0 0; width: 5px; background: var(--blue); }
.hero-green::before { background: var(--green); }
.hero-red::before { background: var(--red); }
.hero-amber::before { background: var(--amber); }
.hero-icon {
  width: 58px; height: 58px; border-radius: 18px; display: grid; place-items: center; flex: 0 0 auto;
  background: var(--blue-soft); color: var(--blue);
}
.hero-green .hero-icon { background: var(--green-soft); color: var(--green); }
.hero-red .hero-icon { background: var(--red-soft); color: var(--red); }
.hero-amber .hero-icon { background: var(--amber-soft); color: var(--amber); }
.hero-icon .icon { width: 30px; height: 30px; }
.hero-body { flex: 1 1 auto; min-width: 0; }
.hero-kicker { text-transform: uppercase; letter-spacing: .1em; font-size: 10px; font-weight: 700; color: var(--muted); margin-bottom: 5px; }
.hero h1 { font-size: 25px; }
.hero p { color: var(--muted); margin-top: 6px; font-size: 14px; }
.chip-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 13px; }
.chip {
  display: inline-flex; align-items: center; gap: 6px;
  background: var(--soft); border: 1px solid var(--line); border-radius: 999px;
  color: #475467; font-size: 11px; padding: 4px 10px; max-width: 100%; overflow-wrap: anywhere;
}
.hero-status { align-self: flex-start; flex: 0 0 auto; }

.kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-top: 16px; }
.kpi-card {
  background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius);
  padding: 17px 18px 16px; box-shadow: var(--shadow); min-width: 0;
  position: relative; overflow: hidden;
}
.kpi-card::after { content: ""; position: absolute; left: 0; right: 0; top: 0; height: 3px; background: var(--blue); opacity: .85; }
.kpi-green::after { background: var(--green); } .kpi-red::after { background: var(--red); }
.kpi-amber::after { background: var(--amber); } .kpi-violet::after { background: var(--violet); }
.kpi-orange::after { background: var(--orange); } .kpi-cyan::after { background: var(--cyan); }
.kpi-slate::after { background: #64748b; }
.kpi-top { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 12px; font-weight: 600; }
.kpi-icon { width: 27px; height: 27px; border-radius: 8px; display: grid; place-items: center; background: var(--blue-soft); color: var(--blue); }
.kpi-icon .icon { width: 15px; height: 15px; }
.kpi-green .kpi-icon { background: var(--green-soft); color: var(--green); }
.kpi-red .kpi-icon { background: var(--red-soft); color: var(--red); }
.kpi-amber .kpi-icon { background: var(--amber-soft); color: var(--amber); }
.kpi-violet .kpi-icon { background: var(--violet-soft); color: var(--violet); }
.kpi-orange .kpi-icon { background: var(--orange-soft); color: var(--orange); }
.kpi-cyan .kpi-icon { background: var(--cyan-soft); color: var(--cyan); }
.kpi-slate .kpi-icon { background: #f1f5f9; color: #475569; }
.kpi-value { font-size: 27px; font-weight: 800; letter-spacing: -.03em; margin-top: 11px; color: var(--ink); overflow-wrap: anywhere; }
.kpi-sub { color: var(--muted); font-size: 11.5px; margin-top: 4px; overflow-wrap: anywhere; }

.pill {
  display: inline-flex; align-items: center; gap: 5px; white-space: nowrap;
  border-radius: 999px; padding: 4px 9px; font-size: 10.5px; font-weight: 700;
  letter-spacing: .03em; text-transform: uppercase; line-height: 1.1;
}
.pill-passed { background: var(--green-soft); color: #15803d; }
.pill-failed { background: var(--red-soft); color: #b42318; }
.pill-skipped { background: var(--amber-soft); color: #b54708; }
.pill-error { background: var(--amber-soft); color: #b54708; }

.card {
  background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius);
  padding: 20px 22px; box-shadow: var(--shadow); min-width: 0;
}
.card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; margin-bottom: 16px; }
.card h3 { font-size: 15px; }
.card-sub { color: var(--muted); font-size: 11.5px; margin-top: 4px; }
.grid-2 { display: grid; grid-template-columns: minmax(0, .85fr) minmax(0, 1.15fr); gap: 16px; margin-top: 16px; }

.distribution-body { display: flex; align-items: center; gap: 26px; }
.donut-wrap { flex: 0 0 180px; max-width: 180px; }
.donut-svg { width: 100%; height: auto; display: block; }
.legend-list { flex: 1 1 auto; display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.legend-row { display: grid; grid-template-columns: 10px minmax(0, 1fr) auto 52px; gap: 9px; align-items: center; }
.legend-dot { width: 9px; height: 9px; border-radius: 50%; }
.legend-name { font-weight: 600; font-size: 13px; }
.legend-value { font-weight: 700; font-variant-numeric: tabular-nums; }
.legend-percent { color: var(--muted); font-size: 11px; text-align: right; font-variant-numeric: tabular-nums; }
.legend-total {
  display: flex; justify-content: space-between; align-items: center; margin-top: 8px; padding-top: 12px;
  border-top: 1px dashed var(--line); color: var(--muted); font-size: 12px;
}
.legend-total strong { color: var(--ink); font-size: 16px; }

.mini-legend { display: flex; gap: 12px; flex-wrap: wrap; font-size: 11px; color: var(--muted); }
.mini-legend span { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.mini-legend i { width: 8px; height: 8px; border-radius: 2px; display: inline-block; }
.service-list { display: flex; flex-direction: column; gap: 12px; max-height: 360px; overflow: auto; padding-right: 4px; }
.service-row { display: grid; grid-template-columns: 155px minmax(80px, 1fr) 58px; align-items: center; gap: 12px; }
.service-meta { min-width: 0; display: flex; flex-direction: column; }
.service-name { font-size: 12.5px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.service-count { color: var(--muted); font-size: 10.5px; margin-top: 2px; }
.bar-track { height: 12px; border-radius: 999px; background: #f2f4f7; overflow: hidden; display: flex; gap: 2px; }
.bar-segment { display: block; height: 100%; min-width: 2px; }
.bar-passed { background: var(--green); } .bar-failed { background: var(--red); } .bar-skipped { background: var(--amber); }
.service-total { font-weight: 700; font-size: 12px; text-align: right; font-variant-numeric: tabular-nums; }
.service-total span { color: var(--muted); font-weight: 500; }

.trend-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.chart-card { padding: 18px 20px 14px; }
.chart-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.chart-stats { display: flex; gap: 16px; flex-wrap: wrap; justify-content: flex-end; }
.stat-mini { display: flex; flex-direction: column; align-items: flex-end; min-width: 68px; }
.stat-mini span { font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: .05em; font-weight: 600; }
.stat-mini strong { font-size: 13px; margin-top: 2px; font-variant-numeric: tabular-nums; }
.chart-legend { display: flex; gap: 14px; color: var(--muted); font-size: 11px; margin: 4px 0 2px; }
.chart-legend span { display: inline-flex; align-items: center; gap: 6px; }
.chart-legend .dot { width: 8px; height: 8px; border-radius: 50%; background: #475467; display: inline-block; }
.chart-legend .dot.predicted { background: transparent; border: 2px dashed #475467; }
.chart-svg { width: 100%; height: auto; display: block; overflow: visible; }
.chart-svg text { font-family: inherit; }
.chart-empty { padding: 30px 16px; text-align: center; color: var(--muted); background: var(--soft); border: 1px dashed var(--line); border-radius: 12px; }
.info-banner {
  display: flex; flex-direction: column; gap: 6px; background: var(--blue-soft); color: #1d4ed8;
  border: 1px solid #bfdbfe; border-radius: 12px; padding: 12px 14px; margin-top: 14px; font-size: 12px;
}
.info-banner span { display: flex; align-items: flex-start; gap: 7px; }
.info-banner .icon { margin-top: 2px; }
.banner-blue { background: var(--blue-soft); color: #1d4ed8; border-color: #bfdbfe; }
.banner-amber { background: var(--amber-soft); color: #b54708; border-color: #fedf89; }
.banner-green { background: var(--green-soft); color: #15803d; border-color: #bbf7d0; }
.banner-red { background: var(--red-soft); color: #b42318; border-color: #fecdca; }

.forecast-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
.forecast-card {
  background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius);
  padding: 18px 20px; box-shadow: var(--shadow); border-top: 4px solid var(--accent, var(--blue)); min-width: 0;
}
.forecast-top { display: flex; align-items: center; gap: 10px; }
.forecast-icon { width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center; background: #f2f4f7; color: var(--accent, var(--blue)); }
.forecast-icon .icon { width: 18px; height: 18px; }
.forecast-title { font-weight: 700; font-size: 12.5px; }
.forecast-method { display: inline-block; color: var(--muted); font-size: 10.5px; margin-top: 2px; }
.forecast-value { font-size: 29px; font-weight: 800; letter-spacing: -.03em; margin-top: 14px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.forecast-caption { color: var(--muted); font-size: 11px; margin-top: 2px; }
.forecast-meta { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px 12px; margin-top: 15px; padding-top: 13px; border-top: 1px dashed var(--line); }
.forecast-meta div { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.forecast-meta span { color: var(--muted); font-size: 10px; text-transform: uppercase; letter-spacing: .04em; font-weight: 600; }
.forecast-meta strong { font-size: 12.5px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }

.regression-banner {
  display: flex; align-items: flex-start; gap: 12px; border-radius: 14px; padding: 15px 17px;
  border: 1px solid var(--line); margin-bottom: 12px;
}
.regression-banner-icon { width: 32px; height: 32px; border-radius: 10px; display: grid; place-items: center; background: rgba(255,255,255,.6); flex: 0 0 auto; }
.regression-banner-icon .icon { width: 18px; height: 18px; }
.regression-banner strong { display: block; font-size: 14px; margin-bottom: 4px; }
.regression-banner span { display: block; font-size: 12px; margin-top: 2px; }
.regression-banner.banner-red { background: var(--red-soft); color: #b42318; border-color: #fecdca; }
.regression-banner.banner-green { background: var(--green-soft); color: #15803d; border-color: #bbf7d0; }
.regression-banner.banner-amber { background: var(--amber-soft); color: #b54708; border-color: #fedf89; }
.baseline-line { color: var(--muted); font-size: 12px; margin: 4px 0 14px; overflow-wrap: anywhere; }
.delta-grid { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 16px; }
.delta-chip {
  display: flex; align-items: center; gap: 9px; background: var(--panel); border: 1px solid var(--line);
  border-radius: 11px; padding: 9px 12px; min-width: 128px; box-shadow: 0 1px 2px rgba(16,24,40,.03);
}
.delta-chip span { color: var(--muted); font-size: 11px; }
.delta-chip strong { font-size: 14px; font-variant-numeric: tabular-nums; }
.delta-chip.delta-green strong { color: #15803d; } .delta-chip.delta-red strong { color: #b42318; }
.delta-chip.delta-amber strong { color: #b54708; } .delta-chip.delta-blue strong { color: #1d4ed8; }
.delta-chip.delta-violet strong { color: #6d28d9; } .delta-chip.delta-orange strong { color: #c2410c; }
.trend-up::after { content: "▲"; font-size: 8px; color: #16a34a; }
.trend-down::after { content: "▼"; font-size: 8px; color: #dc2626; }
.table-block { margin-top: 16px; }
.table-block h4 { font-size: 13px; margin-bottom: 8px; display: flex; align-items: center; gap: 7px; }
.count-badge { background: #f2f4f7; color: #475467; font-size: 10.5px; border-radius: 999px; padding: 1px 7px; font-weight: 700; }
.table-scroll { overflow-x: auto; border: 1px solid var(--line); border-radius: 12px; background: var(--panel); }
.data-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.data-table th {
  text-align: left; color: var(--muted); font-size: 10px; text-transform: uppercase; letter-spacing: .05em;
  padding: 10px 12px; background: var(--soft); border-bottom: 1px solid var(--line); white-space: nowrap;
}
.data-table td { padding: 10px 12px; border-bottom: 1px solid #f2f4f7; vertical-align: top; overflow-wrap: anywhere; }
.data-table tr:last-child td { border-bottom: 0; }
.data-table td.num, .data-table th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.detail-cell { color: var(--muted); font-size: 11.5px; min-width: 160px; }
.history-table td.mono { white-space: nowrap; }

.filter-bar {
  display: flex; align-items: center; gap: 12px; flex-wrap: wrap; background: var(--panel);
  border: 1px solid var(--line); border-radius: 14px; padding: 11px 13px; margin-bottom: 14px;
  box-shadow: 0 1px 2px rgba(16,24,40,.03);
}
.search-wrap { display: flex; align-items: center; gap: 8px; background: var(--soft); border: 1px solid var(--line); border-radius: 9px; padding: 7px 10px; flex: 1 1 260px; max-width: 430px; color: var(--muted); }
.search-wrap input { border: 0; outline: 0; background: transparent; width: 100%; font: inherit; font-size: 12.5px; color: var(--ink); }
.search-wrap input::placeholder { color: #98a2b3; }
.filter-buttons { display: flex; gap: 6px; flex-wrap: wrap; }
.filter-btn {
  border: 1px solid var(--line); background: var(--panel); color: #475467; border-radius: 999px;
  padding: 6px 11px; font: inherit; font-size: 11.5px; font-weight: 600; cursor: pointer; display: inline-flex; gap: 5px; align-items: center;
}
.filter-btn b { font-size: 10.5px; background: #f2f4f7; color: #475467; border-radius: 999px; padding: 1px 6px; }
.filter-btn:hover { background: var(--soft); }
.filter-btn.active { background: #111827; border-color: #111827; color: #fff; }
.filter-btn.active b { background: rgba(255,255,255,.17); color: #fff; }
.filter-count { margin-left: auto; color: var(--muted); font-size: 11.5px; white-space: nowrap; }
.check-group { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; margin-bottom: 12px; overflow: hidden; box-shadow: 0 1px 2px rgba(16,24,40,.03); }
.check-group-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 15px; background: var(--soft); border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.group-title { display: flex; align-items: center; gap: 9px; min-width: 0; }
.service-dot { width: 9px; height: 9px; border-radius: 50%; background: var(--blue); flex: 0 0 auto; }
.group-title h4 { font-size: 13px; overflow-wrap: anywhere; }
.group-count { color: var(--muted); font-size: 11px; }
.group-summary { color: var(--muted); font-size: 11px; white-space: nowrap; }
.check-group-body { padding: 4px 0; }
.check-row {
  display: flex; align-items: flex-start; gap: 10px; padding: 9px 15px;
  border-left: 3px solid transparent; border-bottom: 1px solid #f6f7f9; transition: background .12s;
}
.check-row:last-child { border-bottom: 0; }
.check-row:hover { background: #fcfcfd; }
.check-row.check-failed { border-left-color: var(--red); background: #fffbfa; }
.check-row.check-skipped { border-left-color: var(--amber); background: #fffdf7; }
.check-row.check-passed { border-left-color: transparent; }
.check-status-icon { width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center; flex: 0 0 auto; margin-top: 1px; }
.status-passed { background: var(--green-soft); color: var(--green); }
.status-failed { background: var(--red-soft); color: var(--red); }
.status-skipped { background: var(--amber-soft); color: var(--amber); }
.check-main { flex: 1 1 auto; min-width: 0; }
.check-name { font-size: 12.5px; font-weight: 550; overflow-wrap: anywhere; }
.check-error {
  color: #b42318; background: #fef3f2; border: 1px solid #fee4e2; border-radius: 7px;
  padding: 6px 9px; margin-top: 6px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px; line-height: 1.45; white-space: pre-wrap; overflow-wrap: anywhere;
}
.check-service { color: var(--muted); font-size: 10.5px; background: var(--soft); border: 1px solid var(--line); border-radius: 6px; padding: 2px 7px; white-space: nowrap; margin-top: 1px; }
.check-row .pill { margin-top: 1px; }

.footer { margin-top: 36px; padding-top: 18px; border-top: 1px solid var(--line); color: var(--muted); font-size: 11.5px; display: flex; flex-wrap: wrap; gap: 8px 20px; }
.footer code { font-size: 10.5px; }

@media (max-width: 1180px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .trend-grid { grid-template-columns: 1fr; }
  .forecast-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 980px) {
  .layout { display: block; }
  .sidebar { position: static; width: auto; height: auto; flex-direction: row; align-items: center; flex-wrap: wrap; gap: 12px; padding: 13px 16px; }
  .brand { padding: 0; }
  .nav { flex-direction: row; flex-wrap: wrap; gap: 2px; }
  .nav a { padding: 7px 9px; font-size: 12px; }
  .sidebar-footer { display: none; }
  .main { padding: 18px 16px 34px; }
  .grid-2 { grid-template-columns: 1fr; }
  .forecast-grid { grid-template-columns: 1fr; }
  .topbar { flex-wrap: wrap; }
}
@media (max-width: 620px) {
  .hero { flex-wrap: wrap; padding: 20px; }
  .hero-status { width: 100%; }
  .kpi-grid { grid-template-columns: 1fr; }
  .distribution-body { flex-direction: column; align-items: stretch; }
  .donut-wrap { margin: 0 auto; }
  .service-row { grid-template-columns: 110px minmax(70px, 1fr) 50px; gap: 8px; }
  .check-service { display: none; }
  .chart-head { flex-direction: column; }
  .chart-stats { justify-content: flex-start; }
}
@media print {
  body { background: #fff; }
  .sidebar, .filter-bar { display: none !important; }
  .main { padding: 0; max-width: none; }
  .card, .kpi-card, .forecast-card, .hero, .check-group { box-shadow: none; break-inside: avoid; }
  .check-row { break-inside: avoid; }
}
"""

JS = r"""
(function () {
  var rows = Array.prototype.slice.call(document.querySelectorAll('.check-row'));
  var groups = Array.prototype.slice.call(document.querySelectorAll('.check-group'));
  var buttons = Array.prototype.slice.call(document.querySelectorAll('.filter-btn'));
  var search = document.getElementById('check-search');
  var count = document.getElementById('visible-count');
  var empty = document.getElementById('checks-empty');
  if (!rows.length) { return; }
  var active = 'all';

  function applyFilter() {
    var query = (search && search.value ? search.value : '').trim().toLowerCase();
    var visible = 0;
    rows.forEach(function (row) {
      var statusOk = active === 'all' || row.getAttribute('data-status') === active;
      var text = row.getAttribute('data-search') || '';
      var searchOk = !query || text.indexOf(query) !== -1;
      var show = statusOk && searchOk;
      row.hidden = !show;
      if (show) { visible += 1; }
    });
    groups.forEach(function (group) {
      var groupRows = group.querySelectorAll('.check-row');
      var any = false;
      for (var i = 0; i < groupRows.length; i += 1) {
        if (!groupRows[i].hidden) { any = true; break; }
      }
      group.hidden = !any;
    });
    if (count) { count.textContent = visible + ' of ' + rows.length + ' checks'; }
    if (empty) { empty.hidden = visible !== 0; }
  }

  buttons.forEach(function (button) {
    button.addEventListener('click', function () {
      active = button.getAttribute('data-filter') || 'all';
      buttons.forEach(function (other) { other.classList.toggle('active', other === button); });
      applyFilter();
    });
  });
  if (search) { search.addEventListener('input', applyFilter); }

  var links = Array.prototype.slice.call(document.querySelectorAll('.nav a'));
  links.forEach(function (link) {
    link.addEventListener('click', function () {
      links.forEach(function (other) { other.classList.remove('active'); });
      link.classList.add('active');
    });
  });
})();
"""


def render_html(report: dict[str, Any], json_report_path: str) -> str:
    current = report.get("current")
    operations = (current or {}).get("operations") or {}
    service_count = len({row.get("service") or "general" for row in operations.values() if isinstance(row, dict)}) if isinstance(operations, dict) else 0
    warnings = report.get("warnings") or []
    warnings_html = ""
    if warnings:
        warnings_html = (
            '<section class="section" id="warnings"><div class="section-head"><h2>Warnings</h2></div>'
            '<div class="info-banner banner-amber">'
            + "".join(f'<span>{icon("alert", "icon-sm")} {esc(warning)}</span>' for warning in warnings)
            + "</div></section>"
        )
    test = report.get("test") or {}
    raw_path = test.get("raw_report") or ""
    footer_items = [f"<span>Regression JSON: <code>{esc(json_report_path)}</code></span>"]
    if raw_path:
        footer_items.append(f"<span>Raw CLI report: <code>{esc(raw_path)}</code></span>")
    footer_items.append(f"<span>Generated by reporter.py · schema v{esc(report.get('schema_version', 1))}</span>")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fieldwork Test Report · {esc(report.get('mode') or 'run')} · {esc(str(report.get('status') or 'report').upper())}</title>
<style>{CSS}</style>
</head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-mark">F</div>
      <div><div class="brand-title">Fieldwork QA</div><div class="brand-sub">Regression dashboard</div></div>
    </div>
    <nav class="nav" aria-label="Report sections">
      <a href="#overview" class="active">{icon("grid")}Overview</a>
      <a href="#trends">{icon("trend")}Trends &amp; diagrams</a>
      <a href="#forecast">{icon("activity")}Forecast</a>
      <a href="#regression">{icon("compare")}Regression</a>
      <a href="#checks">{icon("list")}All checks</a>
      <a href="#history">{icon("history")}Run history</a>
    </nav>
    <div class="sidebar-footer">
      <span><strong>Mode:</strong> {esc(report.get('mode') or 'unknown')}</span>
      <span><strong>Generated:</strong><br>{esc(report.get('generated_at') or 'unknown')}</span>
      {"<span><strong>Services:</strong> " + esc(service_count) + "</span>" if service_count else ""}
    </div>
  </aside>

  <main class="main">
    <div class="topbar">
      <div class="crumbs"><span>Reports</span><span>/</span><span>Regression</span><span>/</span><strong>{esc(report.get('mode') or 'run')}</strong></div>
      <div class="topbar-right">{status_pill(report.get('status') if report.get('status') in ('passed', 'failed', 'error') else 'failed', str(report.get('status') or 'unknown').upper())}</div>
    </div>

    <section class="section" id="overview" style="margin-top:0">
      {build_hero(report)}
      {build_kpis(report)}
      <div class="grid-2">
        {build_distribution_card(current)}
        {build_service_card(current)}
      </div>
    </section>

    <section class="section" id="trends">
      <div class="section-head"><div><h2>Trends &amp; diagrams</h2>
        <p class="section-lead">History across recent runs for this mode, with dashed forecasts for the next run.</p>
      </div></div>
      <div class="trend-grid">{build_trends(report)}</div>
    </section>

    <section class="section" id="forecast">
      <div class="section-head"><div><h2>Upcoming request forecast</h2>
        <p class="section-lead">Estimated load for the next run from the historical trend.</p>
      </div></div>
      {build_forecast(report)}
    </section>

    <section class="section" id="regression">
      <div class="section-head"><div><h2>Regression vs baseline</h2>
        <p class="section-lead">Status changes, coverage changes and telemetry deltas compared with the previous run.</p>
      </div></div>
      {build_regression(report)}
    </section>

    <section class="section" id="checks">
      <div class="section-head"><div><h2>All checks</h2>
        <p class="section-lead">Every operation from the current run, grouped by service. Search or filter by status.</p>
      </div></div>
      {build_checks(report)}
    </section>

    <section class="section" id="history">
      <div class="section-head"><div><h2>Run history</h2>
        <p class="section-lead">Recent runs that fed the forecast window, newest first.</p>
      </div></div>
      {build_history(report)}
    </section>

    {warnings_html}

    <footer class="footer">
      {"".join(footer_items)}
    </footer>
  </main>
</div>
<script>{JS}</script>
</body>
</html>
"""
