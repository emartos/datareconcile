"""Unit tests for the core domain models."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from datareconcile.models import (
    ColumnMapping,
    ColumnType,
    Discrepancy,
    DiscrepancyKind,
    FieldDiff,
    ModelValidationError,
    NormalizationConfig,
    ReconciliationReport,
    ReconciliationSummary,
    SchemaMapping,
    ToleranceRule,
)


def make_mapping(**overrides: object) -> SchemaMapping:
    defaults: dict[str, object] = {
        "name": "legacy-orders",
        "source_key": "order_id",
        "target_key": "id",
        "columns": (
            ColumnMapping(source="order_id", target="id", type=ColumnType.INTEGER, nullable=False),
            ColumnMapping(source="amount", target="total", type=ColumnType.DECIMAL),
            ColumnMapping(source="created", target="created_at", type=ColumnType.DATETIME),
        ),
        "tolerances": (ToleranceRule(column="total", absolute=Decimal("0.01")),),
    }
    defaults.update(overrides)
    return SchemaMapping(**defaults)  # type: ignore[arg-type]


class TestColumnMapping:
    def test_accepts_type_as_string(self) -> None:
        column = ColumnMapping(source="a", target="b", type="decimal")  # type: ignore[arg-type]
        assert column.type is ColumnType.DECIMAL

    def test_rejects_unknown_type(self) -> None:
        with pytest.raises(ModelValidationError, match="unknown column type"):
            ColumnMapping(source="a", target="b", type="money")  # type: ignore[arg-type]

    @pytest.mark.parametrize(("source", "target"), [("", "b"), ("a", "  ")])
    def test_rejects_empty_names(self, source: str, target: str) -> None:
        with pytest.raises(ModelValidationError, match="must not be empty"):
            ColumnMapping(source=source, target=target, type=ColumnType.STRING)

    def test_is_frozen(self) -> None:
        column = ColumnMapping(source="a", target="b", type=ColumnType.STRING)
        with pytest.raises(FrozenInstanceError):
            column.source = "c"  # type: ignore[misc]

    def test_round_trip(self) -> None:
        column = ColumnMapping(source="a", target="b", type=ColumnType.DATE, nullable=False)
        assert ColumnMapping.from_dict(column.to_dict()) == column


class TestToleranceRule:
    def test_coerces_strings_and_ints_to_decimal(self) -> None:
        rule = ToleranceRule(column="total", absolute="0.01", relative=1)  # type: ignore[arg-type]
        assert rule.absolute == Decimal("0.01")
        assert rule.relative == Decimal(1)

    def test_rejects_float(self) -> None:
        with pytest.raises(ModelValidationError, match="not float"):
            ToleranceRule(column="total", absolute=0.01)  # type: ignore[arg-type]

    def test_requires_at_least_one_bound(self) -> None:
        with pytest.raises(ModelValidationError, match="requires"):
            ToleranceRule(column="total")

    @pytest.mark.parametrize("value", ["-0.1", "NaN", "Infinity", "abc"])
    def test_rejects_invalid_bounds(self, value: str) -> None:
        with pytest.raises(ModelValidationError):
            ToleranceRule(column="total", absolute=value)  # type: ignore[arg-type]

    def test_serializes_decimal_as_plain_string(self) -> None:
        rule = ToleranceRule(column="total", absolute=Decimal("1E-7"))
        assert rule.to_dict() == {"column": "total", "absolute": "0.0000001", "relative": None}
        assert ToleranceRule.from_dict(rule.to_dict()) == rule


class TestNormalizationConfig:
    def test_defaults(self) -> None:
        config = NormalizationConfig()
        assert config.trim_strings is True
        assert config.casefold_strings is False
        assert config.assume_timezone == "UTC"

    def test_null_tokens_become_tuple(self) -> None:
        config = NormalizationConfig(null_tokens=["", "N/A"])  # type: ignore[arg-type]
        assert config.null_tokens == ("", "N/A")

    def test_rejects_negative_decimal_places(self) -> None:
        with pytest.raises(ModelValidationError, match="decimal_places"):
            NormalizationConfig(decimal_places=-1)

    def test_from_dict_rejects_wrong_types(self) -> None:
        with pytest.raises(ModelValidationError, match="trim_strings must be a boolean"):
            NormalizationConfig.from_dict({"trim_strings": "yes"})
        with pytest.raises(ModelValidationError, match="null_tokens"):
            NormalizationConfig.from_dict({"null_tokens": "NULL"})

    def test_round_trip(self) -> None:
        config = NormalizationConfig(casefold_strings=True, decimal_places=2)
        assert NormalizationConfig.from_dict(config.to_dict()) == config


class TestSchemaMapping:
    def test_valid_mapping(self) -> None:
        mapping = make_mapping()
        assert mapping.key_mapping.target == "id"
        assert mapping.tolerance_for("total") == ToleranceRule(
            column="total", absolute=Decimal("0.01")
        )
        assert mapping.tolerance_for("id") is None

    def test_requires_columns(self) -> None:
        with pytest.raises(ModelValidationError, match="at least one column"):
            make_mapping(columns=())

    def test_keys_must_be_mapped(self) -> None:
        with pytest.raises(ModelValidationError, match="source_key"):
            make_mapping(source_key="missing")
        with pytest.raises(ModelValidationError, match="target_key"):
            make_mapping(target_key="missing")

    def test_rejects_duplicate_columns(self) -> None:
        columns = (
            ColumnMapping(source="id", target="id", type=ColumnType.INTEGER),
            ColumnMapping(source="id", target="other", type=ColumnType.STRING),
        )
        with pytest.raises(ModelValidationError, match="duplicate source columns"):
            make_mapping(source_key="id", target_key="id", columns=columns, tolerances=())

    def test_tolerance_must_reference_numeric_target_column(self) -> None:
        with pytest.raises(ModelValidationError, match="not a mapped target column"):
            make_mapping(tolerances=(ToleranceRule(column="amount", absolute=Decimal(1)),))
        with pytest.raises(ModelValidationError, match="must be numeric"):
            make_mapping(tolerances=(ToleranceRule(column="created_at", absolute=Decimal(1)),))

    def test_rejects_duplicate_tolerances(self) -> None:
        rule = ToleranceRule(column="total", absolute=Decimal(1))
        with pytest.raises(ModelValidationError, match="duplicate tolerance"):
            make_mapping(tolerances=(rule, rule))

    def test_round_trip_through_dict(self) -> None:
        mapping = make_mapping(
            normalization=NormalizationConfig(decimal_places=2, null_tokens=("", "NULL"))
        )
        restored = SchemaMapping.from_dict(json.loads(json.dumps(mapping.to_dict())))
        assert restored == mapping

    def test_from_dict_rejects_malformed_input(self) -> None:
        with pytest.raises(ModelValidationError, match="columns must be a list"):
            SchemaMapping.from_dict({"name": "x", "source_key": "a", "target_key": "b"})


class TestFieldDiff:
    def test_rejects_identical_values(self) -> None:
        with pytest.raises(ModelValidationError, match="identical"):
            FieldDiff(column="total", source_value=1, target_value=1)

    def test_rejects_float_values(self) -> None:
        with pytest.raises(ModelValidationError, match="float"):
            FieldDiff(column="total", source_value=1.5, target_value=2)  # type: ignore[arg-type]

    def test_decimal_is_serialized_as_string(self) -> None:
        diff = FieldDiff(
            column="total", source_value=Decimal("10.50"), target_value=Decimal("10.6")
        )
        assert diff.to_dict() == {
            "column": "total",
            "source_value": {"$decimal": "10.50"},
            "target_value": {"$decimal": "10.6"},
        }
        assert FieldDiff.from_dict(diff.to_dict()) == diff

    def test_null_versus_value(self) -> None:
        diff = FieldDiff(column="note", source_value=None, target_value="")
        assert FieldDiff.from_dict(diff.to_dict()) == diff


class TestDiscrepancy:
    def test_all_kinds_are_defined(self) -> None:
        assert {kind.value for kind in DiscrepancyKind} == {
            "MISSING_IN_TARGET",
            "EXTRA_IN_TARGET",
            "VALUE_MISMATCH",
            "DUPLICATE_SOURCE_KEY",
            "DUPLICATE_TARGET_KEY",
        }

    def test_value_mismatch_requires_fields(self) -> None:
        with pytest.raises(ModelValidationError, match="at least one field diff"):
            Discrepancy(kind=DiscrepancyKind.VALUE_MISMATCH, key="1")

    @pytest.mark.parametrize(
        "kind",
        [
            DiscrepancyKind.MISSING_IN_TARGET,
            DiscrepancyKind.EXTRA_IN_TARGET,
            DiscrepancyKind.DUPLICATE_SOURCE_KEY,
            DiscrepancyKind.DUPLICATE_TARGET_KEY,
        ],
    )
    def test_other_kinds_reject_fields(self, kind: DiscrepancyKind) -> None:
        diff = FieldDiff(column="a", source_value=1, target_value=2)
        with pytest.raises(ModelValidationError, match="must not carry field diffs"):
            Discrepancy(kind=kind, key="1", fields=(diff,))

    def test_fields_are_sorted_by_column(self) -> None:
        item = Discrepancy(
            kind=DiscrepancyKind.VALUE_MISMATCH,
            key="1",
            fields=(
                FieldDiff(column="zeta", source_value=1, target_value=2),
                FieldDiff(column="alpha", source_value="a", target_value="b"),
            ),
        )
        assert [f.column for f in item.fields] == ["alpha", "zeta"]

    def test_rejects_duplicate_field_columns(self) -> None:
        with pytest.raises(ModelValidationError, match="duplicate field diffs"):
            Discrepancy(
                kind=DiscrepancyKind.VALUE_MISMATCH,
                key="1",
                fields=(
                    FieldDiff(column="a", source_value=1, target_value=2),
                    FieldDiff(column="a", source_value=1, target_value=3),
                ),
            )

    def test_round_trip(self) -> None:
        item = Discrepancy(
            kind=DiscrepancyKind.VALUE_MISMATCH,
            key="",
            fields=(FieldDiff(column="total", source_value=Decimal("1.0"), target_value="1.0"),),
        )
        restored = Discrepancy.from_dict(item.to_dict())
        assert restored == item
        assert restored.fields[0].source_value == Decimal("1.0")


class TestReconciliationSummary:
    def test_counts(self) -> None:
        summary = ReconciliationSummary(
            source_rows=10, target_rows=9, matched_rows=8, missing_in_target=1, value_mismatches=1
        )
        assert summary.discrepancy_count == 2
        assert summary.is_clean is False
        assert summary.count_for(DiscrepancyKind.MISSING_IN_TARGET) == 1

    def test_clean_summary(self) -> None:
        assert ReconciliationSummary(source_rows=3, target_rows=3, matched_rows=3).is_clean

    @pytest.mark.parametrize("value", [-1, True, 1.5])
    def test_rejects_invalid_counts(self, value: object) -> None:
        with pytest.raises(ModelValidationError):
            ReconciliationSummary(source_rows=value, target_rows=1, matched_rows=0)  # type: ignore[arg-type]

    def test_matched_cannot_exceed_rows(self) -> None:
        with pytest.raises(ModelValidationError, match="matched_rows"):
            ReconciliationSummary(source_rows=2, target_rows=5, matched_rows=3)

    def test_round_trip(self) -> None:
        summary = ReconciliationSummary(source_rows=4, target_rows=4, matched_rows=3)
        assert ReconciliationSummary.from_dict(summary.to_dict()) == summary


def sample_discrepancies() -> tuple[Discrepancy, ...]:
    return (
        Discrepancy(kind=DiscrepancyKind.EXTRA_IN_TARGET, key="9"),
        Discrepancy(
            kind=DiscrepancyKind.VALUE_MISMATCH,
            key="2",
            fields=(
                FieldDiff(
                    column="total", source_value=Decimal("10.00"), target_value=Decimal("10.50")
                ),
            ),
        ),
        Discrepancy(kind=DiscrepancyKind.MISSING_IN_TARGET, key="10"),
        Discrepancy(kind=DiscrepancyKind.DUPLICATE_SOURCE_KEY, key="2"),
    )


class TestReconciliationReport:
    def test_build_derives_summary_and_sorts(self) -> None:
        report = ReconciliationReport.build(
            mapping_name="legacy-orders",
            discrepancies=sample_discrepancies(),
            source_rows=10,
            target_rows=9,
            matched_rows=7,
        )
        assert [(d.key, d.kind.value) for d in report.discrepancies] == [
            ("10", "MISSING_IN_TARGET"),
            ("2", "DUPLICATE_SOURCE_KEY"),
            ("2", "VALUE_MISMATCH"),
            ("9", "EXTRA_IN_TARGET"),
        ]
        assert report.summary.discrepancy_count == 4
        assert report.summary.value_mismatches == 1

    def test_summary_must_match_list(self) -> None:
        with pytest.raises(ModelValidationError, match="summary reports"):
            ReconciliationReport(
                mapping_name="m",
                summary=ReconciliationSummary(source_rows=1, target_rows=1, matched_rows=1),
                discrepancies=(Discrepancy(kind=DiscrepancyKind.EXTRA_IN_TARGET, key="1"),),
            )

    def test_json_is_deterministic_regardless_of_input_order(self) -> None:
        items = sample_discrepancies()
        first = ReconciliationReport.build(
            mapping_name="m", discrepancies=items, source_rows=5, target_rows=5, matched_rows=2
        )
        second = ReconciliationReport.build(
            mapping_name="m",
            discrepancies=reversed(items),
            source_rows=5,
            target_rows=5,
            matched_rows=2,
        )
        assert first.to_json() == second.to_json()
        assert first.to_json().endswith("\n")

    def test_json_round_trip(self) -> None:
        report = ReconciliationReport.build(
            mapping_name="m",
            discrepancies=sample_discrepancies(),
            source_rows=5,
            target_rows=5,
            matched_rows=2,
        )
        restored = ReconciliationReport.from_json(report.to_json())
        assert restored.to_json() == report.to_json()
        payload = json.loads(report.to_json())
        assert payload["schema_version"] == 1
        assert payload["summary"]["is_clean"] is False

    def test_from_json_rejects_invalid_input(self) -> None:
        with pytest.raises(ModelValidationError, match="invalid JSON"):
            ReconciliationReport.from_json("{")
        with pytest.raises(ModelValidationError, match="schema_version"):
            ReconciliationReport.from_json('{"schema_version": 99, "mapping_name": "m"}')

    def test_empty_report_is_clean(self) -> None:
        report = ReconciliationReport.build(
            mapping_name="m", discrepancies=[], source_rows=0, target_rows=0, matched_rows=0
        )
        assert report.summary.is_clean
