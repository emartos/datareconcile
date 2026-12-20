"""Tests for the core reconciliation engine."""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from datareconcile.adapters import CsvAdapter, DatasetAdapter, Row, SqliteAdapter
from datareconcile.engine import ReconciliationError, reconcile
from datareconcile.generator import SOURCE_TABLE, TARGET_TABLE, OutputFormat, generate
from datareconcile.mapping import load_mapping
from datareconcile.models import (
    ColumnMapping,
    ColumnType,
    DiscrepancyKind,
    NormalizationConfig,
    SchemaMapping,
    ToleranceRule,
)


class _MemoryAdapter(DatasetAdapter):
    """Minimal in-memory adapter for unit tests."""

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


def _basic_mapping(
    *,
    tolerances: tuple[ToleranceRule, ...] = (),
    normalization: NormalizationConfig | None = None,
) -> SchemaMapping:
    return SchemaMapping(
        name="orders",
        source_key="ord_id",
        target_key="order_id",
        columns=(
            ColumnMapping(
                source="ord_id", target="order_id", type=ColumnType.STRING, nullable=False
            ),
            ColumnMapping(source="cust", target="customer", type=ColumnType.STRING, nullable=False),
            ColumnMapping(source="amt", target="amount", type=ColumnType.DECIMAL, nullable=False),
            ColumnMapping(
                source="ts", target="created_at", type=ColumnType.DATETIME, nullable=True
            ),
        ),
        normalization=normalization or NormalizationConfig(),
        tolerances=tolerances,
    )


def test_clean_reconciliation_with_normalization_and_tolerances() -> None:
    mapping = _basic_mapping(
        tolerances=(ToleranceRule(column="amount", absolute=Decimal("0.01")),),
        normalization=NormalizationConfig(
            trim_strings=True,
            casefold_strings=True,
            null_tokens=("", "NULL", "N/A"),
            assume_timezone="Europe/Madrid",
        ),
    )
    src = _MemoryAdapter(
        "src",
        ("ord_id", "cust", "amt", "ts", "ignored_col"),
        [
            {
                "ord_id": "ORD-1",
                "cust": "  Ana López ",
                "amt": "100.00",
                "ts": "2026-06-01T12:00:00",
                "ignored_col": "a",
            },
            {
                "ord_id": "ORD-2",
                "cust": "Bruno",
                "amt": "50.00",
                "ts": "N/A",
                "ignored_col": "b",
            },
        ],
    )
    tgt = _MemoryAdapter(
        "tgt",
        ("order_id", "customer", "amount", "created_at"),
        [
            {
                "order_id": "ORD-2",
                "customer": "bruno",
                "amount": "50.005",
                "created_at": "",
            },
            {
                "order_id": "ORD-1",
                "customer": "ANA LÓPEZ",
                "amount": "100.009",
                "created_at": "2026-06-01T10:00:00Z",
            },
        ],
    )
    report = reconcile(src, tgt, mapping)
    assert report.summary.is_clean
    assert report.summary.source_rows == 2
    assert report.summary.target_rows == 2
    assert report.summary.matched_rows == 2
    assert report.discrepancies == ()


def test_detects_missing_extra_mismatch_and_duplicates() -> None:
    mapping = _basic_mapping(tolerances=(ToleranceRule(column="amount", absolute=Decimal("0.01")),))
    src = _MemoryAdapter(
        "src",
        ("ord_id", "cust", "amt", "ts"),
        [
            {"ord_id": "K1", "cust": "Ana", "amt": "10.00", "ts": None},
            {"ord_id": "K2", "cust": "Bruno", "amt": "20.00", "ts": None},
            {"ord_id": "K3", "cust": "Chloé", "amt": "30.00", "ts": None},
            {"ord_id": "K4", "cust": "DupSrc", "amt": "40.00", "ts": None},
            {"ord_id": "K4", "cust": "DupSrc", "amt": "40.00", "ts": None},
            {"ord_id": "K5", "cust": "DupTgt", "amt": "50.00", "ts": None},
        ],
    )
    tgt = _MemoryAdapter(
        "tgt",
        ("order_id", "customer", "amount", "created_at"),
        [
            {"order_id": "K1", "customer": "Ana", "amount": "10.00", "created_at": None},
            # K2 missing in target
            {"order_id": "K3", "customer": "Chloé", "amount": "30.50", "created_at": None},
            {"order_id": "K4", "customer": "DupSrc", "amount": "40.00", "created_at": None},
            {"order_id": "K5", "customer": "DupTgt", "amount": "50.00", "created_at": None},
            {"order_id": "K5", "customer": "DupTgt", "amount": "50.00", "created_at": None},
            {"order_id": "K6", "customer": "Extra", "amount": "60.00", "created_at": None},
        ],
    )
    report = reconcile(src, tgt, mapping)
    assert not report.summary.is_clean
    assert report.summary.source_rows == 6
    assert report.summary.target_rows == 6
    assert report.summary.matched_rows == 1
    assert report.summary.missing_in_target == 1
    assert report.summary.extra_in_target == 1
    assert report.summary.value_mismatches == 1
    assert report.summary.duplicate_source_keys == 1
    assert report.summary.duplicate_target_keys == 1

    by_key = {(d.key, d.kind): d for d in report.discrepancies}
    assert ("K2", DiscrepancyKind.MISSING_IN_TARGET) in by_key
    assert ("K6", DiscrepancyKind.EXTRA_IN_TARGET) in by_key
    assert ("K4", DiscrepancyKind.DUPLICATE_SOURCE_KEY) in by_key
    assert ("K5", DiscrepancyKind.DUPLICATE_TARGET_KEY) in by_key
    mismatch = by_key[("K3", DiscrepancyKind.VALUE_MISMATCH)]
    assert len(mismatch.fields) == 1
    assert mismatch.fields[0].column == "amount"
    assert mismatch.fields[0].source_value == Decimal("30.00")
    assert mismatch.fields[0].target_value == Decimal("30.50")


def test_relative_tolerance() -> None:
    mapping = _basic_mapping(tolerances=(ToleranceRule(column="amount", relative=Decimal("0.01")),))
    src = _MemoryAdapter(
        "src",
        ("ord_id", "cust", "amt", "ts"),
        [
            {"ord_id": "K1", "cust": "A", "amt": "1000.00", "ts": None},
            {"ord_id": "K2", "cust": "B", "amt": "1000.00", "ts": None},
        ],
    )
    tgt = _MemoryAdapter(
        "tgt",
        ("order_id", "customer", "amount", "created_at"),
        [
            {"order_id": "K1", "customer": "A", "amount": "1009.00", "created_at": None},
            {"order_id": "K2", "customer": "B", "amount": "1020.00", "created_at": None},
        ],
    )
    report = reconcile(src, tgt, mapping)
    assert report.summary.matched_rows == 1
    assert report.summary.value_mismatches == 1
    assert report.discrepancies[0].key == "K2"


def test_missing_mapped_column_raises_reconciliation_error() -> None:
    mapping = _basic_mapping()
    src = _MemoryAdapter("src.csv", ("ord_id", "cust"), [])
    tgt = _MemoryAdapter("tgt.csv", ("order_id", "customer", "amount", "created_at"), [])
    with pytest.raises(ReconciliationError, match=r"src\.csv.*missing mapped column.*amt"):
        reconcile(src, tgt, mapping)


def test_invalid_value_reports_dataset_and_row_number() -> None:
    mapping = _basic_mapping()
    src = _MemoryAdapter(
        "src.csv",
        ("ord_id", "cust", "amt", "ts"),
        [{"ord_id": "K1", "cust": "Ana", "amt": "not-a-number", "ts": None}],
    )
    tgt = _MemoryAdapter("tgt.csv", ("order_id", "customer", "amount", "created_at"), [])
    with pytest.raises(ReconciliationError, match=r"src\.csv row 1.*amt"):
        reconcile(src, tgt, mapping)


def test_null_key_raises_reconciliation_error() -> None:
    mapping = _basic_mapping()
    src = _MemoryAdapter(
        "src.csv",
        ("ord_id", "cust", "amt", "ts"),
        [{"ord_id": "", "cust": "Ana", "amt": "1.00", "ts": None}],
    )
    tgt = _MemoryAdapter("tgt.csv", ("order_id", "customer", "amount", "created_at"), [])
    with pytest.raises(ReconciliationError, match=r"src\.csv row 1: invalid key"):
        reconcile(src, tgt, mapping)


@pytest.mark.parametrize("output_format", [OutputFormat.CSV, OutputFormat.SQLITE])
def test_matches_synthetic_generator_ground_truth_exactly(
    tmp_path: Path, output_format: OutputFormat
) -> None:
    """Critical ground-truth test: exact match on expected_discrepancies, 0 false positives."""
    out = tmp_path / f"gen_{output_format.value}"
    result = generate(out, rows=200, seed=42, discrepancy_rate=0.02, output_format=output_format)
    mapping = load_mapping(result.mapping_path)
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))

    if output_format is OutputFormat.CSV:
        src_ctx: DatasetAdapter = CsvAdapter(result.source_path)
        tgt_ctx: DatasetAdapter = CsvAdapter(result.target_path)
    else:
        src_ctx = SqliteAdapter(result.source_path, SOURCE_TABLE)
        tgt_ctx = SqliteAdapter(result.target_path, TARGET_TABLE)

    with src_ctx as src, tgt_ctx as tgt:
        report = reconcile(src, tgt, mapping)

    assert report.summary.source_rows == result.source_rows
    assert report.summary.target_rows == result.target_rows

    actual = [d.to_dict() for d in report.discrepancies]
    expected = sorted(
        manifest["expected_discrepancies"],
        key=lambda d: (str(d["key"]), str(d["kind"])),
    )
    assert actual == expected

    # Confirm none of the tolerated_differences keys appeared as discrepancies.
    tolerated_keys = {str(t["key"]) for t in manifest["tolerated_differences"]}
    assert tolerated_keys
    reported_keys = {d.key for d in report.discrepancies}
    assert tolerated_keys.isdisjoint(reported_keys)
