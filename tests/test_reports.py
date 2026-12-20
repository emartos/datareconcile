"""Tests for deterministic JSON, HTML, and text report renderers."""

from __future__ import annotations

import json
from decimal import Decimal

from datareconcile.models import (
    REPORT_SCHEMA_VERSION,
    Discrepancy,
    DiscrepancyKind,
    FieldDiff,
    ReconciliationReport,
)
from datareconcile.reports import render_html, render_json, render_text


def _sample_report() -> ReconciliationReport:
    return ReconciliationReport.build(
        mapping_name="legacy-orders",
        source_rows=10,
        target_rows=10,
        matched_rows=7,
        discrepancies=[
            Discrepancy(kind=DiscrepancyKind.MISSING_IN_TARGET, key="ORD-002"),
            Discrepancy(
                kind=DiscrepancyKind.VALUE_MISMATCH,
                key="ORD-001",
                fields=(
                    FieldDiff(
                        column="amount",
                        source_value=Decimal("10.00"),
                        target_value=Decimal("10.50"),
                    ),
                    FieldDiff(
                        column="remarks",
                        source_value=None,
                        target_value="Adjusted",
                    ),
                ),
            ),
            Discrepancy(kind=DiscrepancyKind.EXTRA_IN_TARGET, key="ORD-999"),
        ],
    )


def test_render_json_is_deterministic_and_round_trips() -> None:
    report = _sample_report()
    first = render_json(report)
    second = render_json(report)
    assert first == second
    payload = json.loads(first)
    assert payload["schema_version"] == REPORT_SCHEMA_VERSION
    assert payload["mapping_name"] == "legacy-orders"
    assert ReconciliationReport.from_json(first) == report


def test_render_text_shows_summary_and_truncation() -> None:
    report = _sample_report()
    full = render_text(report)
    assert "Reconciliation Report: legacy-orders" in full
    assert "Status: DISCREPANCIES FOUND" in full
    assert "[VALUE_MISMATCH] ORD-001: amount: 10.00 -> 10.50; remarks: NULL -> Adjusted" in full
    assert "[MISSING_IN_TARGET] ORD-002" in full
    assert "[EXTRA_IN_TARGET] ORD-999" in full

    truncated = render_text(report, max_discrepancies=1)
    assert "... and 2 more discrepancies" in truncated


def test_render_text_clean_report() -> None:
    report = ReconciliationReport.build(
        mapping_name="clean-run",
        source_rows=5,
        target_rows=5,
        matched_rows=5,
        discrepancies=[],
    )
    text = render_text(report)
    assert "Status: CLEAN" in text
    assert "Discrepancies (0)" in text


def test_render_html_is_deterministic_and_escapes_untrusted_content() -> None:
    xss = '<script>alert("xss")</script>'
    report = ReconciliationReport.build(
        mapping_name=f"Migration & {xss}",
        source_rows=2,
        target_rows=2,
        matched_rows=1,
        discrepancies=[
            Discrepancy(
                kind=DiscrepancyKind.VALUE_MISMATCH,
                key=f"KEY-{xss}",
                fields=(
                    FieldDiff(
                        column="notes<img src=x>",
                        source_value=f"Chloé & {xss}",
                        target_value="safe",
                    ),
                ),
            )
        ],
    )
    html_out = render_html(report)
    assert html_out == render_html(report)
    assert html_out.startswith("<!DOCTYPE html>")
    assert "<script>" not in html_out
    assert "<img src=x>" not in html_out
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_out
    assert "Chloé &amp;" in html_out


def test_render_html_clean_and_truncation() -> None:
    clean = ReconciliationReport.build(
        mapping_name="clean-html",
        source_rows=3,
        target_rows=3,
        matched_rows=3,
        discrepancies=[],
    )
    assert "No discrepancies found." in render_html(clean)

    truncated = render_html(_sample_report(), max_discrepancies=1)
    assert "Showing 1 of 3 discrepancies (2 omitted)." in truncated
