"""Deterministic report renderers (JSON, HTML, and plain text).

All renderers are pure functions of a :class:`~datareconcile.models.ReconciliationReport`:
they emit no timestamps or random identifiers, so two identical reports always
render byte-for-byte identically. HTML output escapes all untrusted data with
:func:`html.escape`.
"""

from __future__ import annotations

import html
from decimal import Decimal

from datareconcile.models import (
    REPORT_SCHEMA_VERSION,
    Discrepancy,
    DiscrepancyKind,
    ReconciliationReport,
    ScalarValue,
)

__all__ = [
    "render_html",
    "render_json",
    "render_text",
]


def _format_scalar(value: ScalarValue) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def render_json(report: ReconciliationReport, *, indent: int | None = 2) -> str:
    """Render ``report`` as deterministic JSON (``schema_version = 1``)."""
    return report.to_json(indent=indent)


def render_text(
    report: ReconciliationReport,
    *,
    max_discrepancies: int = 20,
) -> str:
    """Render a concise, human-readable terminal summary of ``report``."""
    summary = report.summary
    status = "CLEAN" if summary.is_clean else "DISCREPANCIES FOUND"
    lines: list[str] = [
        f"Reconciliation Report: {report.mapping_name}",
        f"Status: {status}",
        (
            f"Rows: source={summary.source_rows}  "
            f"target={summary.target_rows}  "
            f"matched={summary.matched_rows}"
        ),
        (
            f"Discrepancies ({summary.discrepancy_count}): "
            f"missing={summary.missing_in_target}  "
            f"extra={summary.extra_in_target}  "
            f"mismatches={summary.value_mismatches}  "
            f"dup_source={summary.duplicate_source_keys}  "
            f"dup_target={summary.duplicate_target_keys}"
        ),
    ]

    if report.discrepancies:
        lines.append("")
        shown = (
            report.discrepancies[:max_discrepancies]
            if max_discrepancies >= 0
            else report.discrepancies
        )
        for item in shown:
            if item.fields:
                diffs = "; ".join(
                    f"{f.column}: {_format_scalar(f.source_value)} -> "
                    f"{_format_scalar(f.target_value)}"
                    for f in item.fields
                )
                lines.append(f"  - [{item.kind.value}] {item.key}: {diffs}")
            else:
                lines.append(f"  - [{item.kind.value}] {item.key}")
        remaining = len(report.discrepancies) - len(shown)
        if remaining > 0:
            lines.append(f"  ... and {remaining} more discrepancies")

    return "\n".join(lines) + "\n"


_HTML_STYLES = """\
:root {
  color-scheme: light;
  --bg: #f8fafc;
  --surface: #ffffff;
  --border: #e2e8f0;
  --text: #0f172a;
  --muted: #475569;
  --ok-bg: #dcfce7;
  --ok-fg: #166534;
  --fail-bg: #fee2e2;
  --fail-fg: #991b1b;
  --warn-bg: #fef3c7;
  --warn-fg: #92400e;
  --info-bg: #e0f2fe;
  --info-fg: #075985;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 2rem 1.5rem;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
.container { max-width: 1080px; margin: 0 auto; }
header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  margin-bottom: 1.5rem;
}
h1 { margin: 0; font-size: 1.5rem; }
.meta { color: var(--muted); font-size: 0.875rem; margin-top: 0.25rem; }
.badge {
  display: inline-block;
  padding: 0.25rem 0.65rem;
  border-radius: 999px;
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.03em;
}
.badge-ok { background: var(--ok-bg); color: var(--ok-fg); }
.badge-fail { background: var(--fail-bg); color: var(--fail-fg); }
.badge-warn { background: var(--warn-bg); color: var(--warn-fg); }
.badge-info { background: var(--info-bg); color: var(--info-fg); }
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 0.75rem;
  margin-bottom: 1.75rem;
}
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 0.5rem;
  padding: 0.85rem 1rem;
}
.card-label { font-size: 0.75rem; color: var(--muted); text-transform: uppercase; }
.card-value { font-size: 1.35rem; font-weight: 700; margin-top: 0.2rem; }
.panel {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 0.5rem;
  overflow: hidden;
}
.panel-header {
  padding: 0.85rem 1rem;
  border-bottom: 1px solid var(--border);
  font-weight: 600;
}
table { width: 100%; border-collapse: collapse; font-size: 0.875rem; }
th, td {
  text-align: left;
  padding: 0.65rem 1rem;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
th {
  background: #f1f5f9;
  font-weight: 600;
  color: var(--muted);
  font-size: 0.75rem;
  text-transform: uppercase;
}
tr:last-child td { border-bottom: none; }
code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.8125rem;
  background: #f1f5f9;
  padding: 0.1rem 0.3rem;
  border-radius: 0.25rem;
}
.diff-list { list-style: none; margin: 0; padding: 0; }
.diff-list li { margin-bottom: 0.25rem; }
.diff-list li:last-child { margin-bottom: 0; }
.empty { padding: 2rem 1rem; text-align: center; color: var(--muted); }
.notice {
  padding: 0.75rem 1rem;
  background: #f8fafc;
  color: var(--muted);
  font-size: 0.875rem;
  border-top: 1px solid var(--border);
}
"""

_KIND_BADGE_CLASS: dict[DiscrepancyKind, str] = {
    DiscrepancyKind.MISSING_IN_TARGET: "badge-fail",
    DiscrepancyKind.EXTRA_IN_TARGET: "badge-info",
    DiscrepancyKind.VALUE_MISMATCH: "badge-warn",
    DiscrepancyKind.DUPLICATE_SOURCE_KEY: "badge-fail",
    DiscrepancyKind.DUPLICATE_TARGET_KEY: "badge-fail",
}


def _render_discrepancy_row(item: Discrepancy) -> str:
    badge_cls = _KIND_BADGE_CLASS[item.kind]
    if item.fields:
        items_html = "".join(
            f"<li><code>{_esc(f.column)}</code>: "
            f"<code>{_esc(_format_scalar(f.source_value))}</code> &rarr; "
            f"<code>{_esc(_format_scalar(f.target_value))}</code></li>"
            for f in item.fields
        )
        details = f'<ul class="diff-list">{items_html}</ul>'
    else:
        details = "&mdash;"
    return (
        "<tr>"
        f"<td><code>{_esc(item.key)}</code></td>"
        f'<td><span class="badge {badge_cls}">{_esc(item.kind.value)}</span></td>'
        f"<td>{details}</td>"
        "</tr>"
    )


def render_html(
    report: ReconciliationReport,
    *,
    max_discrepancies: int | None = None,
) -> str:
    """Render ``report`` as a self-contained, XSS-safe HTML5 document."""
    summary = report.summary
    status_label = "CLEAN" if summary.is_clean else "DISCREPANCIES FOUND"
    status_class = "badge-ok" if summary.is_clean else "badge-fail"

    cards = [
        ("Source rows", summary.source_rows),
        ("Target rows", summary.target_rows),
        ("Matched rows", summary.matched_rows),
        ("Missing in target", summary.missing_in_target),
        ("Extra in target", summary.extra_in_target),
        ("Value mismatches", summary.value_mismatches),
        ("Duplicate source", summary.duplicate_source_keys),
        ("Duplicate target", summary.duplicate_target_keys),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="card-label">{_esc(label)}</div>'
        f'<div class="card-value">{value}</div></div>'
        for label, value in cards
    )

    if report.discrepancies:
        shown = (
            report.discrepancies[:max_discrepancies]
            if max_discrepancies is not None
            else report.discrepancies
        )
        rows_html = "".join(_render_discrepancy_row(item) for item in shown)
        remaining = len(report.discrepancies) - len(shown)
        notice_html = (
            f'<div class="notice">Showing {len(shown)} of {len(report.discrepancies)} '
            f"discrepancies ({remaining} omitted).</div>"
            if remaining > 0
            else ""
        )
        body_html = (
            "<table><thead><tr><th>Key</th><th>Kind</th><th>Field Diffs (Source &rarr; Target)</th>"
            f"</tr></thead><tbody>{rows_html}</tbody></table>{notice_html}"
        )
    else:
        body_html = '<div class="empty">No discrepancies found.</div>'

    title = _esc(report.mapping_name)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>DataReconcile Report — {title}</title>\n"
        f"<style>\n{_HTML_STYLES}</style>\n"
        "</head>\n"
        "<body>\n"
        '<div class="container">\n'
        "<header>\n"
        f"<div><h1>{title}</h1>"
        f'<div class="meta">DataReconcile report &middot; schema v{REPORT_SCHEMA_VERSION}</div>'
        "</div>\n"
        f'<span class="badge {status_class}">{status_label}</span>\n'
        "</header>\n"
        f'<section class="grid">{cards_html}</section>\n'
        '<section class="panel">'
        f'<div class="panel-header">Discrepancies ({summary.discrepancy_count})</div>'
        f"{body_html}</section>\n"
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )
