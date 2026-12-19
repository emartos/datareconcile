from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from textwrap import dedent

import pytest

from datareconcile.mapping import MappingError, dump_mapping, load_mapping, parse_mapping
from datareconcile.models import ColumnType

VALID = dedent(
    """
    version: 1
    name: legacy-orders
    source_key: order_id
    target_key: id
    columns:
      - { source: order_id, target: id, type: integer, nullable: false }
      - { source: cust_name, target: customer_name, type: string }
      - { source: amount, target: total, type: decimal }
      - { source: created, target: created_at, type: datetime }
    normalization:
      trim_strings: true
      casefold_strings: false
      null_tokens: ["", "NULL", "null", "N/A"]
      decimal_places: 2
      assume_timezone: Europe/Madrid
    tolerances:
      - { column: total, absolute: "0.01", relative: "0.0001" }
    """
)


def _replace(old: str, new: str) -> str:
    assert old in VALID
    return VALID.replace(old, new)


def test_parses_valid_mapping() -> None:
    mapping = parse_mapping(VALID)
    assert mapping.name == "legacy-orders"
    assert (mapping.source_key, mapping.target_key) == ("order_id", "id")
    assert [c.target for c in mapping.columns] == ["id", "customer_name", "total", "created_at"]
    assert mapping.columns[0].type is ColumnType.INTEGER
    assert mapping.columns[0].nullable is False
    assert mapping.columns[1].nullable is True
    assert mapping.normalization.null_tokens == ("", "NULL", "null", "N/A")
    assert mapping.normalization.decimal_places == 2
    assert mapping.normalization.assume_timezone == "Europe/Madrid"


def test_tolerances_are_exact_decimals() -> None:
    rule = parse_mapping(VALID).tolerance_for("total")
    assert rule is not None
    assert rule.absolute == Decimal("0.01")
    assert isinstance(rule.absolute, Decimal)
    assert str(rule.relative) == "0.0001"


def test_integer_tolerance_is_accepted() -> None:
    mapping = parse_mapping(_replace('absolute: "0.01", relative: "0.0001"', "absolute: 1"))
    rule = mapping.tolerance_for("total")
    assert rule is not None
    assert rule.absolute == Decimal(1)
    assert rule.relative is None


def test_minimal_mapping_uses_defaults() -> None:
    mapping = parse_mapping(
        "name: m\nsource_key: a\ntarget_key: b\n"
        "columns:\n  - {source: a, target: b, type: string}\n"
    )
    assert mapping.tolerances == ()
    assert mapping.normalization.null_tokens == ("", "NULL", "null")


@pytest.mark.parametrize("value", ["0.01", "1.0e-2", ".5"])
def test_unquoted_float_is_rejected_with_location(value: str) -> None:
    text = _replace('absolute: "0.01", relative: "0.0001"', f"absolute: {value}")
    with pytest.raises(MappingError, match=r"tolerances\[0\]\.absolute \(line 18, column \d+\)"):
        parse_mapping(text)


def test_float_anywhere_is_rejected() -> None:
    with pytest.raises(MappingError, match=r"normalization\.decimal_places"):
        parse_mapping(_replace("decimal_places: 2", "decimal_places: 2.0"))


def test_yaml_syntax_error_reports_location() -> None:
    with pytest.raises(MappingError, match=r"^map.yaml: invalid YAML at line \d+, column \d+"):
        parse_mapping("name: [unclosed\nsource_key: a\n", source="map.yaml")


def test_unsafe_tags_are_rejected() -> None:
    with pytest.raises(MappingError, match="invalid YAML"):
        parse_mapping("name: !!python/object/apply:os.system ['true']\n")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("name: legacy-orders", "nmae: legacy-orders", "unknown key.*'nmae' .did you mean 'name'"),
        ("nullable: false", "nulable: false", r"columns\[0\]: unknown key.*'nulable'"),
        ("trim_strings: true", "trim: true", "normalization: unknown key"),
        ('absolute: "0.01"', 'abs: "0.01"', r"tolerances\[0\]: unknown key"),
        ("source_key: order_id\n", "", "missing required key.*source_key"),
        (
            "{ source: amount, target: total, type: decimal }",
            "{ source: amount, target: total }",
            r"columns\[2\]: missing required key.*type",
        ),
        ("version: 1", "version: 2", "unsupported mapping format version 2"),
        ("version: 1", "version: true", "unsupported mapping format version True"),
    ],
)
def test_structural_errors(old: str, new: str, message: str) -> None:
    with pytest.raises(MappingError, match=message):
        parse_mapping(_replace(old, new))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "document is empty"),
        ("- a\n- b\n", "expected a mapping, got list"),
        ("name: m\nsource_key: a\ntarget_key: a\ncolumns: {a: 1}\n", "columns: expected a list"),
        ("1: x\n", "keys must be strings"),
    ],
)
def test_invalid_documents(text: str, message: str) -> None:
    with pytest.raises(MappingError, match=message):
        parse_mapping(text)


def test_unquoted_null_token_is_explained() -> None:
    with pytest.raises(MappingError, match=r"null_tokens\[1\].*unquoted NULL"):
        parse_mapping(_replace('["", "NULL", "null", "N/A"]', '["", NULL]'))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("column: total,", "column: customer_name,", "must be numeric, got string"),
        ("column: total,", "column: amount,", "is not a mapped target column"),
        ('absolute: "0.01"', 'absolute: "-0.01"', "absolute must be >= 0"),
        ('absolute: "0.01"', 'absolute: "abc"', "not a valid decimal"),
        ('absolute: "0.01", relative: "0.0001"', "absolute: null", "requires 'absolute'"),
        ("source_key: order_id", "source_key: nope", "source_key 'nope' is not among"),
        ("type: datetime", "type: timestamp", "unknown column type"),
        ("target: customer_name", "target: id", "duplicate target columns in mapping: id"),
        ("decimal_places: 2", "decimal_places: -1", "decimal_places must be >= 0"),
    ],
)
def test_domain_errors_are_wrapped(old: str, new: str, message: str) -> None:
    with pytest.raises(MappingError, match=message):
        parse_mapping(_replace(old, new))


def test_load_mapping_from_file(tmp_path: Path) -> None:
    path = tmp_path / "mapping.yaml"
    path.write_text(VALID, encoding="utf-8")
    assert load_mapping(path) == parse_mapping(VALID)
    with pytest.raises(MappingError, match=r"missing.yaml: cannot read mapping file"):
        load_mapping(tmp_path / "missing.yaml")
    path.write_text(_replace("type: datetime", "type: nope"), encoding="utf-8")
    with pytest.raises(MappingError, match=r"^.*mapping.yaml: invalid mapping"):
        load_mapping(path)


def test_dump_round_trips() -> None:
    mapping = parse_mapping(VALID)
    text = dump_mapping(mapping)
    assert "'0.01'" in text
    assert "relative" in text
    assert parse_mapping(text) == mapping
    minimal = parse_mapping(_replace('absolute: "0.01", relative: "0.0001"', 'absolute: "1"'))
    assert "relative" not in dump_mapping(minimal)
    assert parse_mapping(dump_mapping(minimal)) == minimal
