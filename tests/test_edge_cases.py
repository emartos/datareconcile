"""Comprehensive edge-case tests for DataReconcile.

Covers:
- Duplicate key combinations (source-only, target-only, both sides, normalized key collisions,
  integer and Decimal keys).
- Null token variants, whitespace interactions, and non-nullable constraints.
- Unicode edge cases (NFC vs NFD, emojis/ZWJ, RTL, CJK, control chars, HTML/XSS escaping, BOM).
- Boundary dates and datetimes (leap days, century rules, extreme years, UTC midnight, DST).
- High-precision decimals, scientific notation, negative zero, and banker's rounding.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from datareconcile.adapters.base import DatasetAdapter, Row
from datareconcile.adapters.csv_adapter import CsvAdapter
from datareconcile.engine import ReconciliationError, reconcile
from datareconcile.models import (
    ColumnMapping,
    ColumnType,
    DiscrepancyKind,
    NormalizationConfig,
    SchemaMapping,
    ToleranceRule,
)
from datareconcile.normalization import NormalizationError, ValueNormalizer, normalize_value
from datareconcile.reports import render_html, render_json


class _MemAdapter(DatasetAdapter):
    def __init__(self, name: str, columns: tuple[str, ...], rows: list[Row]) -> None:
        self._name = name
        self._columns = columns
        self._rows = rows

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @property
    def source_name(self) -> str:
        return self._name

    def __iter__(self) -> Iterator[Row]:
        yield from self._rows

    def close(self) -> None:
        return None


def _kv_mapping(
    *,
    key_type: ColumnType = ColumnType.STRING,
    val_type: ColumnType = ColumnType.STRING,
    nullable: bool = True,
    normalization: NormalizationConfig | None = None,
    tolerances: tuple[ToleranceRule, ...] = (),
) -> SchemaMapping:
    return SchemaMapping(
        name="edge-case",
        source_key="k",
        target_key="k",
        columns=(
            ColumnMapping(source="k", target="k", type=key_type, nullable=False),
            ColumnMapping(source="v", target="v", type=val_type, nullable=nullable),
        ),
        normalization=normalization or NormalizationConfig(),
        tolerances=tolerances,
    )


class TestDuplicateKeyEdgeCases:
    def test_duplicate_in_source_absent_in_target_reports_duplicate_and_missing(self) -> None:
        mapping = _kv_mapping()
        src = _MemAdapter("src", ("k", "v"), [{"k": "A", "v": "1"}, {"k": "A", "v": "2"}])
        tgt = _MemAdapter("tgt", ("k", "v"), [])

        report = reconcile(src, tgt, mapping)
        kinds = [(d.key, d.kind) for d in report.discrepancies]
        assert kinds == [
            ("A", DiscrepancyKind.DUPLICATE_SOURCE_KEY),
            ("A", DiscrepancyKind.MISSING_IN_TARGET),
        ]
        assert report.summary.matched_rows == 0

    def test_duplicate_in_target_absent_in_source_reports_duplicate_and_extra(self) -> None:
        mapping = _kv_mapping()
        src = _MemAdapter("src", ("k", "v"), [])
        tgt = _MemAdapter("tgt", ("k", "v"), [{"k": "A", "v": "1"}, {"k": "A", "v": "2"}])

        report = reconcile(src, tgt, mapping)
        kinds = [(d.key, d.kind) for d in report.discrepancies]
        assert kinds == [
            ("A", DiscrepancyKind.DUPLICATE_TARGET_KEY),
            ("A", DiscrepancyKind.EXTRA_IN_TARGET),
        ]
        assert report.summary.matched_rows == 0

    def test_duplicate_in_both_sides_three_and_four_times(self) -> None:
        mapping = _kv_mapping()
        src = _MemAdapter(
            "src",
            ("k", "v"),
            [{"k": "A", "v": "1"}, {"k": "A", "v": "2"}, {"k": "A", "v": "3"}],
        )
        tgt = _MemAdapter(
            "tgt",
            ("k", "v"),
            [
                {"k": "A", "v": "1"},
                {"k": "A", "v": "2"},
                {"k": "A", "v": "3"},
                {"k": "A", "v": "4"},
            ],
        )

        report = reconcile(src, tgt, mapping)
        kinds = [(d.key, d.kind) for d in report.discrepancies]
        assert kinds == [
            ("A", DiscrepancyKind.DUPLICATE_SOURCE_KEY),
            ("A", DiscrepancyKind.DUPLICATE_TARGET_KEY),
        ]
        assert report.summary.source_rows == 3
        assert report.summary.target_rows == 4
        assert report.summary.matched_rows == 0

    def test_duplicate_in_target_cancels_prior_match_or_mismatch(self) -> None:
        mapping = _kv_mapping()
        src = _MemAdapter("src", ("k", "v"), [{"k": "M", "v": "ok"}, {"k": "X", "v": "old"}])
        tgt = _MemAdapter(
            "tgt",
            ("k", "v"),
            [
                {"k": "M", "v": "ok"},
                {"k": "M", "v": "ok"},
                {"k": "X", "v": "new"},
                {"k": "X", "v": "new2"},
            ],
        )

        report = reconcile(src, tgt, mapping)
        kinds = [(d.key, d.kind) for d in report.discrepancies]
        assert kinds == [
            ("M", DiscrepancyKind.DUPLICATE_TARGET_KEY),
            ("X", DiscrepancyKind.DUPLICATE_TARGET_KEY),
        ]
        assert report.summary.matched_rows == 0
        assert report.summary.value_mismatches == 0

    def test_normalized_string_integer_and_decimal_key_collisions(self) -> None:
        # Whitespace-padded string keys collide after normalization
        str_report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": " 001 ", "v": "a"}, {"k": "001", "v": "b"}]),
            _MemAdapter("t", ("k", "v"), [{"k": "001", "v": "a"}]),
            _kv_mapping(key_type=ColumnType.STRING),
        )
        assert [(d.key, d.kind) for d in str_report.discrepancies] == [
            ("001", DiscrepancyKind.DUPLICATE_SOURCE_KEY)
        ]

        # Integer keys: "042" and 42 normalize to integer 42 -> key "42"
        int_report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "042", "v": "a"}, {"k": 42, "v": "b"}]),
            _MemAdapter("t", ("k", "v"), [{"k": "42", "v": "a"}]),
            _kv_mapping(key_type=ColumnType.INTEGER),
        )
        assert [(d.key, d.kind) for d in int_report.discrepancies] == [
            ("42", DiscrepancyKind.DUPLICATE_SOURCE_KEY)
        ]

        # Decimal keys: "1.0" and "1.00" with decimal_places=2 collide on key "1.00"
        dec_report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "1.0", "v": "a"}, {"k": "1.00", "v": "b"}]),
            _MemAdapter("t", ("k", "v"), [{"k": "1", "v": "a"}]),
            _kv_mapping(
                key_type=ColumnType.DECIMAL,
                normalization=NormalizationConfig(decimal_places=2),
            ),
        )
        assert [(d.key, d.kind) for d in dec_report.discrepancies] == [
            ("1.00", DiscrepancyKind.DUPLICATE_SOURCE_KEY)
        ]


class TestNullEdgeCases:
    @pytest.mark.parametrize(
        ("src_raw", "tgt_raw"),
        [
            ("", None),
            ("   ", "NULL"),
            ("null", "N/A"),
            (" - ", ""),
            ("N/A", "  NULL  "),
        ],
    )
    def test_diverse_null_spellings_reconcile_as_equal(
        self, src_raw: str | None, tgt_raw: str | None
    ) -> None:
        cfg = NormalizationConfig(null_tokens=("", "NULL", "null", "N/A", "-"))
        mapping = _kv_mapping(normalization=cfg)
        report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "1", "v": src_raw}]),
            _MemAdapter("t", ("k", "v"), [{"k": "1", "v": tgt_raw}]),
            mapping,
        )
        assert report.summary.is_clean
        assert report.summary.matched_rows == 1

    def test_null_versus_non_null_mismatch_even_with_large_tolerance(self) -> None:
        mapping = _kv_mapping(
            val_type=ColumnType.DECIMAL,
            nullable=True,
            tolerances=(ToleranceRule(column="v", absolute=Decimal("1000000")),),
        )
        report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "1", "v": "NULL"}]),
            _MemAdapter("t", ("k", "v"), [{"k": "1", "v": "0"}]),
            mapping,
        )
        assert report.summary.value_mismatches == 1
        diff = report.discrepancies[0].fields[0]
        assert diff.source_value is None
        assert diff.target_value == Decimal("0")

    def test_null_key_raises_reconciliation_error(self) -> None:
        mapping = _kv_mapping()
        with pytest.raises(ReconciliationError, match="invalid key"):
            reconcile(
                _MemAdapter("s", ("k", "v"), [{"k": "NULL", "v": "x"}]),
                _MemAdapter("t", ("k", "v"), []),
                mapping,
            )


class TestUnicodeAndEscapingEdgeCases:
    def test_nfc_and_nfd_are_distinct_code_point_sequences(self) -> None:
        nfc = unicodedata.normalize("NFC", "café")
        nfd = unicodedata.normalize("NFD", "café")
        assert nfc != nfd

        mapping = _kv_mapping()
        report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "1", "v": nfc}]),
            _MemAdapter("t", ("k", "v"), [{"k": "1", "v": nfd}]),
            mapping,
        )
        assert report.summary.value_mismatches == 1

    @pytest.mark.parametrize(
        "text",
        [
            "👨‍👩‍👧‍👦 family 🇪🇸",
            "مرحبا بالعالم",
            "שלום עולם",
            "東京データ移行テスト",
            "line1\nline2\tindented",
            "control\x1fchar",
        ],
    )
    def test_emojis_rtl_cjk_and_control_chars_reconcile_cleanly(self, text: str) -> None:
        mapping = _kv_mapping(normalization=NormalizationConfig(trim_strings=False))
        report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "1", "v": text}]),
            _MemAdapter("t", ("k", "v"), [{"k": "1", "v": text}]),
            mapping,
        )
        assert report.summary.is_clean
        assert report.summary.matched_rows == 1

    def test_html_and_json_reports_escape_xss_and_preserve_unicode(self) -> None:
        payload = "<script>alert(\"xss & 'quote'\")</script> 東京 🇪🇸"
        mapping = _kv_mapping()
        report = reconcile(
            _MemAdapter("s", ("k", "v"), [{"k": "<b>1</b>", "v": payload}]),
            _MemAdapter("t", ("k", "v"), [{"k": "<b>1</b>", "v": "safe"}]),
            mapping,
        )
        html_out = render_html(report)
        assert "<script>" not in html_out
        assert "<b>1</b>" not in html_out
        assert "&lt;script&gt;" in html_out
        assert "&lt;b&gt;1&lt;/b&gt;" in html_out
        assert "東京 🇪🇸" in html_out

        json_out = render_json(report)
        parsed = json.loads(json_out)
        assert parsed["discrepancies"][0]["key"] == "<b>1</b>"
        assert parsed["discrepancies"][0]["fields"][0]["source_value"] == payload

    def test_utf8_bom_csv_reconciles_with_plain_utf8_csv(self, tmp_path: Path) -> None:
        src_path = tmp_path / "src.csv"
        tgt_path = tmp_path / "tgt.csv"
        src_path.write_text("k,v\n1,Renée 東京\n", encoding="utf-8")
        tgt_path.write_text("\ufeffk,v\n1,Renée 東京\n", encoding="utf-8")

        mapping = _kv_mapping()
        with CsvAdapter(src_path) as src, CsvAdapter(tgt_path) as tgt:
            report = reconcile(src, tgt, mapping)
        assert report.summary.is_clean
        assert report.summary.matched_rows == 1


class TestBoundaryDateAndDatetimeEdgeCases:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2024-02-29", "2024-02-29"),
            ("2000-02-29", "2000-02-29"),
            ("0001-01-01", "0001-01-01"),
            ("9999-12-31", "9999-12-31"),
        ],
    )
    def test_valid_boundary_dates(self, raw: str, expected: str) -> None:
        assert normalize_value(raw, ColumnType.DATE) == expected

    @pytest.mark.parametrize("raw", ["2023-02-29", "1900-02-29", "2025-13-01", "2025-00-10"])
    def test_invalid_calendar_dates_rejected(self, raw: str) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.DATE)

    def test_utc_midnight_date_rollover_matches(self) -> None:
        a = normalize_value("2025-12-31T23:30:00-02:00", ColumnType.DATETIME)
        b = normalize_value("2026-01-01T01:30:00Z", ColumnType.DATETIME)
        assert a == b == "2026-01-01T01:30:00Z"

    def test_dst_transitions_in_europe_madrid_and_america_new_york(self) -> None:
        madrid = ValueNormalizer(NormalizationConfig(assume_timezone="Europe/Madrid"))
        # Before spring-forward (2026-03-29): CET is UTC+1
        assert madrid.normalize("2026-03-29T01:30:00", ColumnType.DATETIME) == (
            "2026-03-29T00:30:00Z"
        )
        # After spring-forward (2026-03-29): CEST is UTC+2
        assert madrid.normalize("2026-03-29T03:30:00", ColumnType.DATETIME) == (
            "2026-03-29T01:30:00Z"
        )
        # Explicit offset during fall-back (2026-10-25): unambiguous
        assert madrid.normalize("2026-10-25T02:30:00+02:00", ColumnType.DATETIME) == (
            "2026-10-25T00:30:00Z"
        )
        assert madrid.normalize("2026-10-25T02:30:00+01:00", ColumnType.DATETIME) == (
            "2026-10-25T01:30:00Z"
        )

        ny = ValueNormalizer(NormalizationConfig(assume_timezone="America/New_York"))
        # Winter EST (UTC-5) vs summer EDT (UTC-4)
        assert ny.normalize("2026-01-15T12:00:00", ColumnType.DATETIME) == "2026-01-15T17:00:00Z"
        assert ny.normalize("2026-07-15T12:00:00", ColumnType.DATETIME) == "2026-07-15T16:00:00Z"

    def test_fractional_seconds_trailing_zeros_normalized(self) -> None:
        assert (
            normalize_value("2026-06-01T12:00:00.500000Z", ColumnType.DATETIME)
            == "2026-06-01T12:00:00.5Z"
        )
        assert (
            normalize_value("2026-06-01T12:00:00.000000Z", ColumnType.DATETIME)
            == "2026-06-01T12:00:00Z"
        )
        assert (
            normalize_value("2026-06-01T12:00:00.000123+00:00", ColumnType.DATETIME)
            == "2026-06-01T12:00:00.000123Z"
        )


class TestHighPrecisionDecimalEdgeCases:
    def test_high_precision_decimal_preserves_all_digits(self) -> None:
        raw = "12345678901234567890.12345678"
        val = normalize_value(raw, ColumnType.DECIMAL)
        assert val == Decimal(raw)
        assert str(val) == raw

    def test_scientific_notation_reconciles_with_fixed_point(self) -> None:
        mapping = _kv_mapping(val_type=ColumnType.DECIMAL)
        report = reconcile(
            _MemAdapter(
                "s",
                ("k", "v"),
                [
                    {"k": "1", "v": "1.5E+3"},
                    {"k": "2", "v": "2.5e-4"},
                    {"k": "3", "v": "-0.00"},
                ],
            ),
            _MemAdapter(
                "t",
                ("k", "v"),
                [
                    {"k": "1", "v": "1500"},
                    {"k": "2", "v": "0.00025"},
                    {"k": "3", "v": "0"},
                ],
            ),
            mapping,
        )
        assert report.summary.is_clean
        assert report.summary.matched_rows == 3

    def test_bankers_rounding_half_even_ties(self) -> None:
        cfg_int = NormalizationConfig(decimal_places=0)
        assert normalize_value("2.5", ColumnType.DECIMAL, cfg_int) == Decimal("2")
        assert normalize_value("3.5", ColumnType.DECIMAL, cfg_int) == Decimal("4")

        cfg_2dp = NormalizationConfig(decimal_places=2)
        assert normalize_value("0.005", ColumnType.DECIMAL, cfg_2dp) == Decimal("0.00")
        assert normalize_value("0.015", ColumnType.DECIMAL, cfg_2dp) == Decimal("0.02")

    @pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1,234.56", "$10.00"])
    def test_non_finite_and_formatted_decimals_rejected(self, raw: str) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.DECIMAL)
