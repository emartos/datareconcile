from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from datareconcile.adapters import RawValue, open_dataset
from datareconcile.generator import (
    AMOUNT_TOLERANCE,
    SOURCE_COLUMNS,
    SOURCE_TABLE,
    TARGET_COLUMNS,
    TARGET_TABLE,
    GenerationResult,
    GeneratorError,
    OutputFormat,
    build_mapping,
    generate,
)
from datareconcile.mapping import load_mapping
from datareconcile.models import Discrepancy, DiscrepancyKind

NULLS = {None, "", "NULL", "null", "N/A"}


def _rows(path: Path, table: str) -> list[dict[str, RawValue]]:
    with open_dataset(path, table=table) as adapter:
        return list(adapter)


def _manifest(result: GenerationResult) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    return data


@pytest.fixture(params=list(OutputFormat))
def generated(request: pytest.FixtureRequest, tmp_path: Path) -> GenerationResult:
    return generate(tmp_path, rows=400, seed=42, discrepancy_rate=0.01, output_format=request.param)


def test_writes_all_files(generated: GenerationResult) -> None:
    for path in (
        generated.source_path,
        generated.target_path,
        generated.mapping_path,
        generated.manifest_path,
    ):
        assert path.is_file()
    with open_dataset(generated.source_path, table=SOURCE_TABLE) as adapter:
        assert adapter.columns == SOURCE_COLUMNS
    with open_dataset(generated.target_path, table=TARGET_TABLE) as adapter:
        assert adapter.columns == TARGET_COLUMNS


def test_generated_mapping_loads_with_yaml_parser(generated: GenerationResult) -> None:
    mapping = load_mapping(generated.mapping_path)
    assert mapping == build_mapping()
    rule = mapping.tolerance_for("total_amount")
    assert rule is not None
    assert rule.absolute == AMOUNT_TOLERANCE


def test_manifest_matches_generated_data(generated: GenerationResult) -> None:
    manifest = _manifest(generated)
    source = _rows(generated.source_path, SOURCE_TABLE)
    target = _rows(generated.target_path, TARGET_TABLE)
    assert manifest["source"]["rows"] == len(source) == generated.source_rows
    assert manifest["target"]["rows"] == len(target) == generated.target_rows

    source_counts = Counter(row["inv_id"] for row in source)
    target_counts = Counter(row["invoice_id"] for row in target)
    source_by_key = {row["inv_id"]: row for row in source}
    target_by_key = {row["invoice_id"]: row for row in target}
    expected = [Discrepancy.from_dict(d) for d in manifest["expected_discrepancies"]]
    by_kind = Counter(d.kind.value for d in expected)
    assert by_kind == {k: v for k, v in manifest["expected_counts"].items() if v}
    assert set(by_kind) == {kind.value for kind in DiscrepancyKind}
    touched: set[str] = set()

    for discrepancy in expected:
        key = discrepancy.key
        touched.add(key)
        if discrepancy.kind is DiscrepancyKind.MISSING_IN_TARGET:
            assert source_counts[key] == 1
            assert target_counts[key] == 0
        elif discrepancy.kind is DiscrepancyKind.EXTRA_IN_TARGET:
            assert source_counts[key] == 0
            assert target_counts[key] == 1
        elif discrepancy.kind is DiscrepancyKind.DUPLICATE_SOURCE_KEY:
            assert source_counts[key] == 2
            assert target_counts[key] == 1
        elif discrepancy.kind is DiscrepancyKind.DUPLICATE_TARGET_KEY:
            assert source_counts[key] == 1
            assert target_counts[key] == 2
        else:
            (diff,) = discrepancy.fields
            src, dst = source_by_key[key], target_by_key[key]
            if diff.column == "total_amount":
                assert diff.source_value == Decimal(str(src["amount"]))
                assert diff.target_value == Decimal(str(dst["total_amount"]))
                assert isinstance(diff.source_value, Decimal)
                assert isinstance(diff.target_value, Decimal)
                assert abs(diff.source_value - diff.target_value) > AMOUNT_TOLERANCE
            else:
                assert diff.column == "customer_name"
                assert diff.source_value == src["cust_name"]
                assert diff.target_value == dst["customer_name"]
                assert diff.source_value != diff.target_value

    for item in manifest["tolerated_differences"]:
        tolerated_key = str(item["key"])
        touched.add(tolerated_key)
        src, dst = source_by_key[tolerated_key], target_by_key[tolerated_key]
        if item["kind"] == "DECIMAL_DRIFT_WITHIN_TOLERANCE":
            delta = abs(Decimal(str(src["amount"])) - Decimal(str(dst["total_amount"])))
            assert Decimal(0) < delta <= AMOUNT_TOLERANCE
        elif item["kind"] == "WHITESPACE_PADDING":
            assert dst["customer_name"] != src["cust_name"]
            assert str(dst["customer_name"]).strip() == src["cust_name"]
        else:
            assert item["kind"] == "NULL_TOKEN_VARIANT"
            assert src["notes"] in NULLS
            assert dst["remarks"] in {"NULL", "N/A", "null"}
        assert item["target_value"] == dst[item["column"]]

    # Every row that was not touched by an injection must be identical.
    for row_key, src in source_by_key.items():
        if row_key in touched:
            continue
        dst = target_by_key[row_key]
        for source_column, target_column in zip(SOURCE_COLUMNS, TARGET_COLUMNS, strict=True):
            if src[source_column] in NULLS:
                assert dst[target_column] in NULLS
            else:
                assert src[source_column] == dst[target_column]


def test_injections_use_distinct_rows(generated: GenerationResult) -> None:
    manifest = _manifest(generated)
    keys = [d["key"] for d in manifest["expected_discrepancies"]]
    keys += [t["key"] for t in manifest["tolerated_differences"]]
    assert len(keys) == len(set(keys))


def test_same_seed_is_byte_identical(tmp_path: Path) -> None:
    first = generate(tmp_path / "a", rows=300, seed=7)
    second = generate(tmp_path / "b", rows=300, seed=7)
    for name in ("source_path", "target_path", "mapping_path", "manifest_path"):
        a: Path = getattr(first, name)
        b: Path = getattr(second, name)
        assert a.read_bytes() == b.read_bytes(), name


def test_same_seed_sqlite_has_identical_content(tmp_path: Path) -> None:
    first = generate(tmp_path / "a", rows=200, seed=3, output_format="sqlite")
    second = generate(tmp_path / "b", rows=200, seed=3, output_format="sqlite")
    assert _rows(first.target_path, TARGET_TABLE) == _rows(second.target_path, TARGET_TABLE)
    assert first.manifest_path.read_bytes() == second.manifest_path.read_bytes()


def test_different_seed_changes_output(tmp_path: Path) -> None:
    first = generate(tmp_path / "a", rows=300, seed=1)
    second = generate(tmp_path / "b", rows=300, seed=2)
    assert first.source_path.read_bytes() != second.source_path.read_bytes()
    assert _manifest(first)["expected_discrepancies"] != _manifest(second)["expected_discrepancies"]


def test_target_csv_has_bom_and_unicode(tmp_path: Path) -> None:
    result = generate(tmp_path, rows=500, seed=11)
    assert result.target_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert not result.source_path.read_bytes().startswith(b"\xef\xbb\xbf")
    text = result.source_path.read_text(encoding="utf-8")
    assert any(ord(char) > 127 for char in text)


@pytest.mark.parametrize(
    ("rows", "rate", "per_kind"),
    [(1000, 0.01, 10), (1000, 0.0, 0), (100, 0.001, 1), (16, 0.5, 2), (7, 0.5, 0)],
)
def test_discrepancy_counts_scale_with_rate(
    tmp_path: Path, rows: int, rate: float, per_kind: int
) -> None:
    result = generate(tmp_path, rows=rows, seed=5, discrepancy_rate=rate)
    manifest = _manifest(result)
    counts = manifest["expected_counts"]
    assert counts["MISSING_IN_TARGET"] == per_kind
    assert counts["EXTRA_IN_TARGET"] == per_kind
    assert counts["VALUE_MISMATCH"] == 2 * per_kind
    assert len(manifest["tolerated_differences"]) == 3 * per_kind
    assert result.source_rows == rows + per_kind
    assert result.target_rows == rows + per_kind  # -missing +duplicate +extra


def test_refuses_to_overwrite_unless_asked(tmp_path: Path) -> None:
    generate(tmp_path, rows=50, seed=1)
    with pytest.raises(GeneratorError, match="refusing to overwrite"):
        generate(tmp_path, rows=50, seed=2)
    result = generate(tmp_path, rows=50, seed=2, overwrite=True)
    assert _manifest(result)["seed"] == 2


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"rows": 0, "seed": 1}, "rows must be a positive integer"),
        ({"rows": True, "seed": 1}, "rows must be a positive integer"),
        ({"rows": 10, "seed": "1"}, "seed must be an integer"),
        ({"rows": 10, "seed": 1, "discrepancy_rate": 1.5}, "between 0 and 1"),
    ],
)
def test_rejects_invalid_parameters(tmp_path: Path, kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(GeneratorError, match=message):
        generate(tmp_path, **kwargs)
