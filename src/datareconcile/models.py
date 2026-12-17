"""Core domain models: schema mappings, discrepancies, and reconciliation reports.

All models are frozen dataclasses with validation in ``__post_init__``, so an
instance is either valid or was never created. Numeric tolerances and decimal
field values use :class:`decimal.Decimal` so that comparisons never inherit
binary floating-point error. Serialization is deterministic: keys are emitted
in a fixed order, discrepancies are sorted, and ``Decimal`` values are rendered
as tagged objects ({"$decimal": "..."}) so that a JSON round trip
preserves their type.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import StrEnum

__all__ = [
    "REPORT_SCHEMA_VERSION",
    "ColumnMapping",
    "ColumnType",
    "Discrepancy",
    "DiscrepancyKind",
    "FieldDiff",
    "ModelValidationError",
    "NormalizationConfig",
    "ReconciliationReport",
    "ReconciliationSummary",
    "ScalarValue",
    "SchemaMapping",
    "ToleranceRule",
]

type ScalarValue = str | int | Decimal | bool | None
"""Value a field can hold once it has been normalized."""


class ModelValidationError(ValueError):
    """Raised when a domain model violates one of its invariants."""


class ColumnType(StrEnum):
    """Logical type a mapped column is normalized to before comparison."""

    STRING = "string"
    INTEGER = "integer"
    DECIMAL = "decimal"
    BOOLEAN = "boolean"
    DATE = "date"
    DATETIME = "datetime"


class DiscrepancyKind(StrEnum):
    """Category of a difference found between source and target."""

    MISSING_IN_TARGET = "MISSING_IN_TARGET"
    EXTRA_IN_TARGET = "EXTRA_IN_TARGET"
    VALUE_MISMATCH = "VALUE_MISMATCH"
    DUPLICATE_SOURCE_KEY = "DUPLICATE_SOURCE_KEY"
    DUPLICATE_TARGET_KEY = "DUPLICATE_TARGET_KEY"


def _require_name(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ModelValidationError(f"{field_name} must be a string")
    if not value.strip():
        raise ModelValidationError(f"{field_name} must not be empty")
    return value


def _require_count(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ModelValidationError(f"{field_name} must be an integer")
    if value < 0:
        raise ModelValidationError(f"{field_name} must be >= 0")
    return value


def _to_decimal(value: object, field_name: str) -> Decimal:
    """Coerce ``int``, ``str`` or ``Decimal`` to a finite ``Decimal``; reject ``float``."""
    if isinstance(value, bool | float):
        raise ModelValidationError(
            f"{field_name} must be a Decimal, int, or decimal string, not {type(value).__name__}"
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int | str):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ModelValidationError(f"{field_name} is not a valid decimal: {value!r}") from exc
    else:
        raise ModelValidationError(f"{field_name} must be a Decimal, int, or decimal string")
    if not result.is_finite():
        raise ModelValidationError(f"{field_name} must be finite")
    return result


def _decimal_to_str(value: Decimal) -> str:
    return format(value, "f")


def _check_scalar(value: object, field_name: str) -> None:
    if isinstance(value, float):
        raise ModelValidationError(f"{field_name} must not be a float; use Decimal")
    if value is None or isinstance(value, str | int | Decimal):
        if isinstance(value, Decimal) and not value.is_finite():
            raise ModelValidationError(f"{field_name} must be finite")
        return
    raise ModelValidationError(f"{field_name} has unsupported type {type(value).__name__}")


def _scalar_to_json(value: ScalarValue) -> object:
    """Encode a scalar; decimals become a tagged object to keep their type."""
    if isinstance(value, Decimal):
        return {"$decimal": _decimal_to_str(value)}
    return value


def _find_duplicates(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    duplicates: list[str] = []
    for value in values:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    return duplicates


def _expect_mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ModelValidationError(f"{field_name} must be an object")
    return value


def _expect_str(value: object, field_name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ModelValidationError(f"{field_name} must be a string")
    if not allow_empty:
        _require_name(value, field_name)
    return value


def _expect_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ModelValidationError(f"{field_name} must be a boolean")
    return value


def _optional_decimal(value: object, field_name: str) -> Decimal | None:
    return None if value is None else _to_decimal(value, field_name)


def _expect_scalar(value: object, field_name: str) -> ScalarValue:
    if value is None or isinstance(value, str | int | bool):
        return value
    if isinstance(value, Mapping) and set(value) == {"$decimal"}:
        return _to_decimal(value["$decimal"], field_name)
    raise ModelValidationError(
        f"{field_name} must be a string, integer, boolean, null, "
        "or a decimal object with a single '$decimal' key"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ToleranceRule:
    """Allowed numeric difference for one mapped column.

    ``absolute`` is the maximum absolute difference and ``relative`` the maximum
    relative difference (as a fraction, e.g. ``Decimal("0.001")`` for 0.1 %).
    At least one of them must be set. ``column`` names the *target* column.
    """

    column: str
    absolute: Decimal | None = None
    relative: Decimal | None = None

    def __post_init__(self) -> None:
        _require_name(self.column, "column")
        if self.absolute is None and self.relative is None:
            raise ModelValidationError("a tolerance requires 'absolute', 'relative', or both")
        for name in ("absolute", "relative"):
            value: Decimal | None = getattr(self, name)
            if value is None:
                continue
            coerced = _to_decimal(value, name)
            if coerced < 0:
                raise ModelValidationError(f"{name} must be >= 0")
            object.__setattr__(self, name, coerced)

    def to_dict(self) -> dict[str, object]:
        return {
            "column": self.column,
            "absolute": None if self.absolute is None else _decimal_to_str(self.absolute),
            "relative": None if self.relative is None else _decimal_to_str(self.relative),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ToleranceRule:
        return cls(
            column=_expect_str(data.get("column"), "column"),
            absolute=_optional_decimal(data.get("absolute"), "absolute"),
            relative=_optional_decimal(data.get("relative"), "relative"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class NormalizationConfig:
    """Rules applied to raw values before they are compared.

    Naive datetimes are interpreted in ``assume_timezone`` (an IANA name).
    ``null_tokens`` lists raw strings that are treated as null.
    """

    trim_strings: bool = True
    casefold_strings: bool = False
    null_tokens: tuple[str, ...] = ("", "NULL", "null")
    decimal_places: int | None = None
    assume_timezone: str = "UTC"

    def __post_init__(self) -> None:
        for name in ("trim_strings", "casefold_strings"):
            if not isinstance(getattr(self, name), bool):
                raise ModelValidationError(f"{name} must be a boolean")
        if self.decimal_places is not None:
            _require_count(self.decimal_places, "decimal_places")
        _require_name(self.assume_timezone, "assume_timezone")
        tokens = tuple(self.null_tokens)
        for token in tokens:
            if not isinstance(token, str):
                raise ModelValidationError("null_tokens must contain only strings")
        object.__setattr__(self, "null_tokens", tokens)

    def to_dict(self) -> dict[str, object]:
        return {
            "trim_strings": self.trim_strings,
            "casefold_strings": self.casefold_strings,
            "null_tokens": list(self.null_tokens),
            "decimal_places": self.decimal_places,
            "assume_timezone": self.assume_timezone,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> NormalizationConfig:
        defaults = cls()
        tokens = data.get("null_tokens", defaults.null_tokens)
        if isinstance(tokens, str) or not isinstance(tokens, Iterable):
            raise ModelValidationError("null_tokens must be a list of strings")
        places = data.get("decimal_places", defaults.decimal_places)
        if places is not None and (isinstance(places, bool) or not isinstance(places, int)):
            raise ModelValidationError("decimal_places must be an integer or null")
        return cls(
            trim_strings=_expect_bool(
                data.get("trim_strings", defaults.trim_strings), "trim_strings"
            ),
            casefold_strings=_expect_bool(
                data.get("casefold_strings", defaults.casefold_strings), "casefold_strings"
            ),
            null_tokens=tuple(tokens),
            decimal_places=places,
            assume_timezone=_expect_str(
                data.get("assume_timezone", defaults.assume_timezone), "assume_timezone"
            ),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ColumnMapping:
    """Maps one source column to one target column with an expected logical type."""

    source: str
    target: str
    type: ColumnType
    nullable: bool = True

    def __post_init__(self) -> None:
        _require_name(self.source, "source")
        _require_name(self.target, "target")
        raw_type: object = self.type
        if not isinstance(raw_type, ColumnType):
            try:
                object.__setattr__(self, "type", ColumnType(raw_type))  # type: ignore[arg-type]
            except ValueError as exc:
                raise ModelValidationError(f"unknown column type: {raw_type!r}") from exc
        if not isinstance(self.nullable, bool):
            raise ModelValidationError("nullable must be a boolean")

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "target": self.target,
            "type": self.type.value,
            "nullable": self.nullable,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ColumnMapping:
        raw_type = data.get("type")
        try:
            column_type = ColumnType(_expect_str(raw_type, "type"))
        except ValueError as exc:
            raise ModelValidationError(f"unknown column type: {raw_type!r}") from exc
        return cls(
            source=_expect_str(data.get("source"), "source"),
            target=_expect_str(data.get("target"), "target"),
            type=column_type,
            nullable=_expect_bool(data.get("nullable", True), "nullable"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class SchemaMapping:
    """Declarative mapping between a source schema and a target schema.

    ``source_key`` and ``target_key`` are column names in their respective
    schemas and must appear among the mapped columns. Tolerance ``column``
    values refer to target column names.
    """

    name: str
    source_key: str
    target_key: str
    columns: tuple[ColumnMapping, ...]
    normalization: NormalizationConfig = field(default_factory=NormalizationConfig)
    tolerances: tuple[ToleranceRule, ...] = ()

    def __post_init__(self) -> None:
        _require_name(self.name, "name")
        _require_name(self.source_key, "source_key")
        _require_name(self.target_key, "target_key")
        columns = tuple(self.columns)
        if not columns:
            raise ModelValidationError("a schema mapping needs at least one column")
        for column in columns:
            if not isinstance(column, ColumnMapping):
                raise ModelValidationError("columns must contain ColumnMapping instances")
        object.__setattr__(self, "columns", columns)

        for label, names in (
            ("source", [c.source for c in columns]),
            ("target", [c.target for c in columns]),
        ):
            duplicates = _find_duplicates(names)
            if duplicates:
                raise ModelValidationError(
                    f"duplicate {label} columns in mapping: {', '.join(duplicates)}"
                )
        if self.source_key not in {c.source for c in columns}:
            raise ModelValidationError(
                f"source_key {self.source_key!r} is not among the mapped source columns"
            )
        if self.target_key not in {c.target for c in columns}:
            raise ModelValidationError(
                f"target_key {self.target_key!r} is not among the mapped target columns"
            )
        if not isinstance(self.normalization, NormalizationConfig):
            raise ModelValidationError("normalization must be a NormalizationConfig")

        tolerances = tuple(self.tolerances)
        by_target = {c.target: c for c in columns}
        for rule in tolerances:
            if not isinstance(rule, ToleranceRule):
                raise ModelValidationError("tolerances must contain ToleranceRule instances")
            mapped = by_target.get(rule.column)
            if mapped is None:
                raise ModelValidationError(
                    f"tolerance column {rule.column!r} is not a mapped target column"
                )
            if mapped.type not in (ColumnType.DECIMAL, ColumnType.INTEGER):
                raise ModelValidationError(
                    f"tolerance column {rule.column!r} must be numeric, got {mapped.type.value}"
                )
        duplicates = _find_duplicates(rule.column for rule in tolerances)
        if duplicates:
            raise ModelValidationError(f"duplicate tolerance rules: {', '.join(duplicates)}")
        object.__setattr__(self, "tolerances", tolerances)

    @property
    def key_mapping(self) -> ColumnMapping:
        """The column mapping that carries the record key."""
        return next(c for c in self.columns if c.source == self.source_key)

    def tolerance_for(self, target_column: str) -> ToleranceRule | None:
        """Return the tolerance rule for a target column, if any."""
        return next((rule for rule in self.tolerances if rule.column == target_column), None)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "source_key": self.source_key,
            "target_key": self.target_key,
            "columns": [c.to_dict() for c in self.columns],
            "normalization": self.normalization.to_dict(),
            "tolerances": [t.to_dict() for t in self.tolerances],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> SchemaMapping:
        raw_columns = data.get("columns")
        if not isinstance(raw_columns, list):
            raise ModelValidationError("columns must be a list")
        raw_tolerances = data.get("tolerances", [])
        if not isinstance(raw_tolerances, list):
            raise ModelValidationError("tolerances must be a list")
        raw_normalization = data.get("normalization", {})
        if not isinstance(raw_normalization, Mapping):
            raise ModelValidationError("normalization must be a mapping")
        return cls(
            name=_expect_str(data.get("name"), "name"),
            source_key=_expect_str(data.get("source_key"), "source_key"),
            target_key=_expect_str(data.get("target_key"), "target_key"),
            columns=tuple(
                ColumnMapping.from_dict(_expect_mapping(c, "column")) for c in raw_columns
            ),
            normalization=NormalizationConfig.from_dict(raw_normalization),
            tolerances=tuple(
                ToleranceRule.from_dict(_expect_mapping(t, "tolerance")) for t in raw_tolerances
            ),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class FieldDiff:
    """Difference between the normalized source and target values of one field."""

    column: str
    source_value: ScalarValue
    target_value: ScalarValue

    def __post_init__(self) -> None:
        _require_name(self.column, "column")
        _check_scalar(self.source_value, "source_value")
        _check_scalar(self.target_value, "target_value")
        if self.source_value == self.target_value and type(self.source_value) is type(
            self.target_value
        ):
            raise ModelValidationError(f"field diff for {self.column!r} has identical values")

    def to_dict(self) -> dict[str, object]:
        return {
            "column": self.column,
            "source_value": _scalar_to_json(self.source_value),
            "target_value": _scalar_to_json(self.target_value),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FieldDiff:
        return cls(
            column=_expect_str(data.get("column"), "column"),
            source_value=_expect_scalar(data.get("source_value"), "source_value"),
            target_value=_expect_scalar(data.get("target_value"), "target_value"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Discrepancy:
    """One difference found for a record key.

    Only ``VALUE_MISMATCH`` carries field diffs, and it must carry at least one.
    """

    kind: DiscrepancyKind
    key: str
    fields: tuple[FieldDiff, ...] = ()

    def __post_init__(self) -> None:
        raw_kind: object = self.kind
        if not isinstance(raw_kind, DiscrepancyKind):
            try:
                object.__setattr__(self, "kind", DiscrepancyKind(raw_kind))  # type: ignore[arg-type]
            except ValueError as exc:
                raise ModelValidationError(f"unknown discrepancy kind: {raw_kind!r}") from exc
        if not isinstance(self.key, str):
            raise ModelValidationError("key must be a string")
        fields = tuple(self.fields)
        for diff in fields:
            if not isinstance(diff, FieldDiff):
                raise ModelValidationError("fields must contain FieldDiff instances")
        if self.kind is DiscrepancyKind.VALUE_MISMATCH and not fields:
            raise ModelValidationError("VALUE_MISMATCH requires at least one field diff")
        if self.kind is not DiscrepancyKind.VALUE_MISMATCH and fields:
            raise ModelValidationError(f"{self.kind.value} must not carry field diffs")
        duplicates = _find_duplicates(diff.column for diff in fields)
        if duplicates:
            raise ModelValidationError(f"duplicate field diffs: {', '.join(duplicates)}")
        object.__setattr__(self, "fields", tuple(sorted(fields, key=lambda d: d.column)))

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "key": self.key,
            "fields": [f.to_dict() for f in self.fields],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Discrepancy:
        raw_kind = _expect_str(data.get("kind"), "kind")
        try:
            kind = DiscrepancyKind(raw_kind)
        except ValueError as exc:
            raise ModelValidationError(f"unknown discrepancy kind: {raw_kind!r}") from exc
        raw_fields = data.get("fields", [])
        if not isinstance(raw_fields, list):
            raise ModelValidationError("fields must be a list")
        return cls(
            kind=kind,
            key=_expect_str(data.get("key"), "key", allow_empty=True),
            fields=tuple(FieldDiff.from_dict(_expect_mapping(f, "field")) for f in raw_fields),
        )


def _discrepancy_sort_key(item: Discrepancy) -> tuple[str, str]:
    return (item.key, item.kind.value)


_SUMMARY_FIELDS: tuple[tuple[str, DiscrepancyKind], ...] = (
    ("missing_in_target", DiscrepancyKind.MISSING_IN_TARGET),
    ("extra_in_target", DiscrepancyKind.EXTRA_IN_TARGET),
    ("value_mismatches", DiscrepancyKind.VALUE_MISMATCH),
    ("duplicate_source_keys", DiscrepancyKind.DUPLICATE_SOURCE_KEY),
    ("duplicate_target_keys", DiscrepancyKind.DUPLICATE_TARGET_KEY),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReconciliationSummary:
    """Row counts and discrepancy counts for one reconciliation run."""

    source_rows: int
    target_rows: int
    matched_rows: int
    missing_in_target: int = 0
    extra_in_target: int = 0
    value_mismatches: int = 0
    duplicate_source_keys: int = 0
    duplicate_target_keys: int = 0

    def __post_init__(self) -> None:
        for name in (
            "source_rows",
            "target_rows",
            "matched_rows",
            *(name for name, _ in _SUMMARY_FIELDS),
        ):
            _require_count(getattr(self, name), name)
        if self.matched_rows > min(self.source_rows, self.target_rows):
            raise ModelValidationError("matched_rows cannot exceed source_rows or target_rows")

    @property
    def discrepancy_count(self) -> int:
        return sum(int(getattr(self, name)) for name, _ in _SUMMARY_FIELDS)

    @property
    def is_clean(self) -> bool:
        """True when no discrepancy of any kind was found."""
        return self.discrepancy_count == 0

    def count_for(self, kind: DiscrepancyKind) -> int:
        name = next(name for name, k in _SUMMARY_FIELDS if k is kind)
        return int(getattr(self, name))

    @classmethod
    def from_discrepancies(
        cls,
        discrepancies: Iterable[Discrepancy],
        *,
        source_rows: int,
        target_rows: int,
        matched_rows: int,
    ) -> ReconciliationSummary:
        """Build a summary whose per-kind counts are derived from ``discrepancies``."""
        counts = dict.fromkeys((name for name, _ in _SUMMARY_FIELDS), 0)
        names = {kind: name for name, kind in _SUMMARY_FIELDS}
        for item in discrepancies:
            counts[names[item.kind]] += 1
        return cls(
            source_rows=source_rows,
            target_rows=target_rows,
            matched_rows=matched_rows,
            **counts,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "source_rows": self.source_rows,
            "target_rows": self.target_rows,
            "matched_rows": self.matched_rows,
            "missing_in_target": self.missing_in_target,
            "extra_in_target": self.extra_in_target,
            "value_mismatches": self.value_mismatches,
            "duplicate_source_keys": self.duplicate_source_keys,
            "duplicate_target_keys": self.duplicate_target_keys,
            "discrepancy_count": self.discrepancy_count,
            "is_clean": self.is_clean,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ReconciliationSummary:
        def count(name: str, default: int | None = None) -> int:
            value = data.get(name, default)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ModelValidationError(f"{name} must be an integer")
            return value

        return cls(
            source_rows=count("source_rows"),
            target_rows=count("target_rows"),
            matched_rows=count("matched_rows"),
            missing_in_target=count("missing_in_target", 0),
            extra_in_target=count("extra_in_target", 0),
            value_mismatches=count("value_mismatches", 0),
            duplicate_source_keys=count("duplicate_source_keys", 0),
            duplicate_target_keys=count("duplicate_target_keys", 0),
        )


REPORT_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class ReconciliationReport:
    """Full result of reconciling a source dataset against a target dataset.

    Discrepancies are stored sorted by ``(key, kind)`` so that two reports with
    the same findings serialize identically regardless of input order.
    """

    mapping_name: str
    summary: ReconciliationSummary
    discrepancies: tuple[Discrepancy, ...] = ()

    def __post_init__(self) -> None:
        _require_name(self.mapping_name, "mapping_name")
        if not isinstance(self.summary, ReconciliationSummary):
            raise ModelValidationError("summary must be a ReconciliationSummary")
        discrepancies = tuple(self.discrepancies)
        for item in discrepancies:
            if not isinstance(item, Discrepancy):
                raise ModelValidationError("discrepancies must contain Discrepancy instances")
        for _, kind in _SUMMARY_FIELDS:
            actual = sum(1 for item in discrepancies if item.kind is kind)
            expected = self.summary.count_for(kind)
            if actual != expected:
                raise ModelValidationError(
                    f"summary reports {expected} {kind.value} but the list contains {actual}"
                )
        object.__setattr__(
            self, "discrepancies", tuple(sorted(discrepancies, key=_discrepancy_sort_key))
        )

    @classmethod
    def build(
        cls,
        *,
        mapping_name: str,
        discrepancies: Iterable[Discrepancy],
        source_rows: int,
        target_rows: int,
        matched_rows: int,
    ) -> ReconciliationReport:
        """Create a report and derive the summary counts from the discrepancies."""
        items = tuple(discrepancies)
        summary = ReconciliationSummary.from_discrepancies(
            items, source_rows=source_rows, target_rows=target_rows, matched_rows=matched_rows
        )
        return cls(mapping_name=mapping_name, summary=summary, discrepancies=items)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "mapping_name": self.mapping_name,
            "summary": self.summary.to_dict(),
            "discrepancies": [d.to_dict() for d in self.discrepancies],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        """Serialize to JSON with a trailing newline and stable key order."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ReconciliationReport:
        version = data.get("schema_version", REPORT_SCHEMA_VERSION)
        if version != REPORT_SCHEMA_VERSION:
            raise ModelValidationError(f"unsupported report schema_version: {version!r}")
        raw_summary = _expect_mapping(data.get("summary"), "summary")
        raw_items = data.get("discrepancies", [])
        if not isinstance(raw_items, list):
            raise ModelValidationError("discrepancies must be a list")
        return cls(
            mapping_name=_expect_str(data.get("mapping_name"), "mapping_name"),
            summary=ReconciliationSummary.from_dict(raw_summary),
            discrepancies=tuple(
                Discrepancy.from_dict(_expect_mapping(d, "discrepancy")) for d in raw_items
            ),
        )

    @classmethod
    def from_json(cls, text: str) -> ReconciliationReport:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelValidationError(f"invalid JSON: {exc}") from exc
        return cls.from_dict(_expect_mapping(data, "report"))
